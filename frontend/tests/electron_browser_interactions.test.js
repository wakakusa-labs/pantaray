const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const Module = require('node:module');
const { test } = require('node:test');
const { fakeBrowserElectron } = require('./helpers/browser_electron_fakes');

const DIST = path.join(__dirname, '../electron/dist/browser');
const { MAX_SNAPSHOT_CHARS } = require(`${DIST}/snapshot.js`);

const ENGINE_WORLD = 77;

/**
 * A page whose accessibility tree, document and nodes the test sets; CDP answers from it. Every
 * node is in the main frame, covered by nothing unless in `covered`, and `focused` names the
 * document's active element, whose description `described` may give shadow roots. A node's box
 * is in `boxes` (a default one otherwise); `onInput` sees each input event with the debugger,
 * and `dragStarted` is whether the page let a drag start.
 */
function harness() {
  const page = {
    loaderId: 'doc-1',
    nodes: [],
    gone: new Set(),
    native: new Map(),
    covered: new Set(),
    focused: 1,
    described: new Map(),
    shadowFocus: new Map(),
    refusal: null,
    boxes: new Map(),
    onInput: () => undefined,
    dragStarted: false,
  };
  let boxed = null;
  const fake = fakeBrowserElectron({
    cdp: async (method, params, { debuggerApi }) => {
      if (method === 'Page.getFrameTree')
        return { frameTree: { frame: { id: 'main', loaderId: page.loaderId } } };
      if (method === 'Page.createIsolatedWorld') return { executionContextId: ENGINE_WORLD };
      if (method === 'Accessibility.getFullAXTree') return { nodes: page.nodes };
      if (method === 'DOM.resolveNode') {
        if (page.gone.has(params.backendNodeId)) throw new Error('No node with given id found');
        return { object: { objectId: String(params.backendNodeId) } };
      }
      if (method === 'Runtime.evaluate') return { result: { objectId: String(page.focused) } };
      if (method === 'DOM.describeNode') {
        const id = params.objectId === undefined ? params.backendNodeId : Number(params.objectId);
        return { node: page.described.get(id) ?? { backendNodeId: id } };
      }
      if (method === 'Runtime.callFunctionOn') {
        const node = Number(params.objectId);
        const fn = params.functionDeclaration;
        if (fn.includes('isConnected')) return { result: { value: true } };
        if (fn.includes("'datetime-local'")) {
          return { result: { value: page.native.get(node) ?? null } };
        }
        if (fn.includes('ShadowRoot')) return { result: { value: !page.covered.has(node) } };
        if (fn.includes('activeElement; }')) {
          const inner = page.shadowFocus.get(node);
          return { result: inner === undefined ? { value: null } : { objectId: String(inner) } };
        }
        if (fn.includes('this.options')) return { result: { value: page.refusal } };
        if (fn.includes('defaultPrevented')) return { result: { value: page.dragStarted } };
        return { result: { value: true } };
      }
      if (method === 'DOM.getContentQuads') {
        boxed = params.backendNodeId;
        const [x, y, w, h] = page.boxes.get(boxed) ?? [10, 20, 100, 40];
        return { quads: [[x, y, x + w, y, x + w, y + h, x, y + h]] };
      }
      if (method === 'Page.getLayoutMetrics') {
        return {
          cssLayoutViewport: { pageX: 0, pageY: 0, clientWidth: 1280, clientHeight: 800 },
          cssVisualViewport: { pageX: 0, pageY: 0 },
        };
      }
      if (method.startsWith('Input.dispatch')) page.onInput(method, params, debuggerApi);
      if (method === 'DOM.getNodeForLocation') {
        const inside = ([x, y, w, h]) =>
          params.x >= x && params.x < x + w && params.y >= y && params.y < y + h;
        const hit = [...page.boxes].find(([, box]) => inside(box))?.[0] ?? boxed;
        return { backendNodeId: hit, frameId: 'main' };
      }
      return {};
    },
  });
  const modules = [
    'browserSession',
    'browserResponder',
    'capture',
    'snapshot',
    'interactions',
    'drag',
  ];
  const fresh = () => modules.forEach((name) => delete require.cache[`${DIST}/${name}.js`]);
  fresh();
  const originalLoad = Module._load;
  Module._load = function patchedLoad(request, parent, isMain) {
    return request === 'electron'
      ? fake.electron
      : originalLoad.call(this, request, parent, isMain);
  };
  let loaded;
  try {
    loaded = { ...require(`${DIST}/browserSession.js`), ...require(`${DIST}/browserResponder.js`) };
  } finally {
    Module._load = originalLoad;
    fresh();
  }
  const answers = [];
  const respond = loaded.createBrowserResponder({
    sessions: loaded.createBrowserSessions({
      getBackendPort: () => 49152,
      pages: { opened() {}, touched() {}, closed() {} },
    }),
    localArtifactRoot: fs.mkdtempSync(path.join(os.tmpdir(), 'pantaray-browser-')),
    postAnswer: async (body) => answers.push(body),
  });
  let next = 0;
  const run = async (operation) => {
    next += 1;
    await respond({
      operation_request_id: `op-${next}`,
      session_id: 'session-1',
      operation,
      policy: {
        allow_network: true,
        file_roots: [],
        private_roots: [],
        private_root_exceptions: [],
        secret_paths: [],
        write_hosts: [],
      },
      user_browser: null,
    });
    return answers.at(-1).result;
  };
  const commands = () => fake.windows[0].webContents.debugger.commands;
  const mouse = () => commands().filter((command) => command.method === 'Input.dispatchMouseEvent');
  const keys = () => commands().filter((command) => command.method === 'Input.dispatchKeyEvent');
  /** Each input event as [method's last word, type, x, y], and interception turning on or off. */
  const input = () =>
    commands()
      .filter(({ method }) => method.startsWith('Input.'))
      .map(({ method, params }) =>
        method === 'Input.setInterceptDrags'
          ? ['intercept', params.enabled]
          : [method.slice('Input.dispatch'.length), params.type, params.x, params.y]
      );
  return { page, run, fake, commands, mouse, keys, input };
}

const ax = (nodeId, role, name, backendDOMNodeId, extra = {}) => ({
  nodeId,
  ignored: false,
  role: { value: role },
  name: { value: name },
  backendDOMNodeId,
  ...extra,
});
const root = (...children) => ax('root', 'RootWebArea', 'Page', 1, { childIds: children });
const opened = async () => {
  const h = harness();
  await h.run({ action: 'navigate', target: { kind: 'web', url: 'https://a.example/' } });
  return h;
};

// Catches: a ref that changes or names another node across snapshots, a ref that outlives its
// document, a subtree snapshot that shows the whole page, and page text outside `snapshot`.
test('refs name the same node across snapshots and die with their document', async () => {
  const h = await opened();
  const tree = [
    ax('h', 'heading', 'Counter', 2, { properties: [{ name: 'level', value: { value: 1 } }] }),
    ax('b', 'button', 'Add one', 3, { childIds: ['bt'] }),
    ax('bt', 'StaticText', 'Add one', 30),
    ax('c', 'combobox', 'Color', 4, { value: { value: 'Red' }, childIds: ['o1', 'o2'] }),
    ax('o1', 'option', 'Red', 5, { properties: [{ name: 'selected', value: { value: true } }] }),
    ax('o2', 'option', 'Blue', 6),
    ax('t', 'StaticText', 'Count 0', 7),
  ];
  h.page.nodes = [root('h', 'b', 'c', 't'), ...tree];
  const first = await h.run({ action: 'snapshot', ref: null });
  assert.equal(
    first.page_data.snapshot,
    [
      '- heading "Counter" [level=1] [ref=e1]',
      '- button "Add one" [ref=e2]',
      '- combobox "Color" [ref=e3]: Red',
      '  - option "Red" [selected] [ref=e4]',
      '  - option "Blue" [ref=e5]',
      '- text: Count 0',
    ].join('\n')
  );
  assert.equal(first.truncated, null);

  h.page.nodes = [root('c', 'h'), ...tree];
  const second = await h.run({ action: 'snapshot', ref: null });
  assert.match(
    second.page_data.snapshot,
    /combobox "Color" \[ref=e3\][\s\S]*heading "Counter" .*\[ref=e1\]/
  );
  assert.equal((await h.run({ action: 'click', ref: 'e2' })).code, 'BROWSER_REF_UNKNOWN');
  const subtree = await h.run({ action: 'snapshot', ref: 'e3' });
  assert.equal(subtree.page_data.snapshot.split('\n')[0], '- combobox "Color" [ref=e3]: Red');
  assert.doesNotMatch(subtree.page_data.snapshot, /heading/);

  h.page.loaderId = 'doc-2';
  assert.equal((await h.run({ action: 'hover', ref: 'e3' })).code, 'BROWSER_REF_UNKNOWN');
  assert.deepEqual(h.mouse(), []);
});

// Catches: a click sent to whatever now sits where a removed element was.
test('a ref whose node left the page is stale and nothing is clicked', async () => {
  const h = await opened();
  h.page.nodes = [root('b'), ax('b', 'button', 'Remove me', 3)];
  await h.run({ action: 'snapshot', ref: null });
  h.page.gone.add(3);
  assert.equal((await h.run({ action: 'click', ref: 'e1' })).code, 'BROWSER_REF_STALE');
  assert.deepEqual(h.mouse(), []);
});

// Catches: a snapshot past its bound sent whole or cut without saying so, and refs handed out for
// lines that were cut.
test('a long snapshot is cut at a line, says so, and names only what it shows', async () => {
  const h = await opened();
  const ids = Array.from({ length: 2_000 }, (_, i) => `n${i}`);
  h.page.nodes = [
    root(...ids),
    ...ids.map((id, i) => ax(id, 'button', `Button number ${i}`, 10 + i)),
  ];
  const cut = await h.run({ action: 'snapshot', ref: null });
  assert.equal(cut.truncated, 'snapshot_too_long');
  assert.ok(cut.page_data.snapshot.length <= MAX_SNAPSHOT_CHARS);
  const last = Number(/\[ref=e(\d+)\]$/.exec(cut.page_data.snapshot)[1]);
  assert.ok(last < 2_000);
  assert.equal((await h.run({ action: 'hover', ref: `e${last}` })).status, 'ok');
  assert.equal((await h.run({ action: 'hover', ref: `e${last + 1}` })).code, 'BROWSER_REF_UNKNOWN');
});

// Catches: a click on a list box or picker, which opens native UI on the user's display, and a
// select that clicks or reports a missing option as done.
test('no click reaches a list box or picker; select sets options without the mouse', async () => {
  const h = await opened();
  h.page.nodes = [root('s', 'b'), ax('s', 'combobox', 'Color', 3), ax('b', 'button', 'Go', 4)];
  await h.run({ action: 'snapshot', ref: null });
  h.page.native.set(3, 'list box');
  const refused = await h.run({ action: 'click', ref: 'e1' });
  assert.equal(refused.code, 'BROWSER_ACTION_FAILED');
  assert.equal((await h.run({ action: 'select', ref: 'e1', values: ['Blue'] })).status, 'ok');
  h.page.refusal = 'A value is not an option of this list box.';
  const missing = await h.run({ action: 'select', ref: 'e1', values: ['Green'] });
  assert.equal(missing.code, 'BROWSER_ACTION_FAILED');
  assert.deepEqual(h.mouse(), []);

  assert.equal((await h.run({ action: 'click', ref: 'e2' })).status, 'ok');
  assert.deepEqual(
    h.mouse().map(({ params }) => [params.type, params.x, params.y]),
    ['mouseMoved', 'mousePressed', 'mouseReleased'].map((type) => [type, 60, 40])
  );
});

// Catches: a shortcut that types its letter, and a chord whose modifier never reaches the key.
test('press sends a chord with its modifiers and text only without a shortcut modifier', async () => {
  const h = await opened();
  await h.run({ action: 'press', key: 'Control+a' });
  await h.run({ action: 'press', key: 'Shift+A' });
  const keys = h
    .commands()
    .filter(({ method, params }) => method === 'Input.dispatchKeyEvent' && params.key.length === 1)
    .map(({ params }) => [params.type, params.modifiers, params.text ?? null]);
  const [control, shift] = [2, 8];
  assert.deepEqual(keys, [
    ['rawKeyDown', control, null],
    ['keyUp', control, null],
    ['keyDown', shift, 'A'],
    ['keyUp', shift, null],
  ]);
  assert.equal((await h.run({ action: 'press', key: 'Hyper+x' })).code, 'BROWSER_ACTION_FAILED');
});

// Catches: a page function run in the page's own world, where page script can replace what it
// calls (`closest`, `localName`) and so hide a list box or a picker from the check.
test('every page function runs in the engine world', async () => {
  const h = await opened();
  h.page.nodes = [root('b', 'f'), ax('b', 'button', 'Go', 3), ax('f', 'textbox', 'Name', 4)];
  await h.run({ action: 'snapshot', ref: null });
  await h.run({ action: 'click', ref: 'e1' });
  await h.run({ action: 'type', ref: 'e2', text: 'Ada' });
  await h.run({ action: 'press', key: 'Enter' });
  const resolved = h.commands().filter(({ method }) => method === 'DOM.resolveNode');
  assert.ok(resolved.length > 0);
  for (const { params } of resolved) assert.equal(params.executionContextId, ENGINE_WORLD);
  const focus = h.commands().filter(({ method }) => method === 'Runtime.evaluate');
  assert.ok(focus.length > 0);
  for (const { params } of focus) assert.equal(params.contextId, ENGINE_WORLD);
});

// Catches: a click or hover that lands on whatever covers the ref's element, such as an overlay
// that turns a click on Cancel into one on Confirm.
test('no click or hover reaches an element that covers the ref', async () => {
  const h = await opened();
  h.page.nodes = [root('b'), ax('b', 'button', 'Cancel', 3)];
  await h.run({ action: 'snapshot', ref: null });
  h.page.covered.add(3);
  for (const action of ['click', 'hover']) {
    const refused = await h.run({ action, ref: 'e1' });
    assert.equal(refused.code, 'BROWSER_ACTION_FAILED');
    assert.match(refused.message, /Another element covers this one/);
  }
  assert.deepEqual(h.mouse(), []);
});

// Catches: a key that opens a focused list box (Space, Enter, the arrows), one hidden in a
// closed shadow root, and typing into a picker field; Tab still leaves.
test('keys reach a focused list box only to leave it, and typing in a picker is refused', async () => {
  const h = await opened();
  h.page.nodes = [root('f'), ax('f', 'combobox', 'Search', 4)];
  await h.run({ action: 'snapshot', ref: null });
  // The document's focus is on a host whose closed shadow root holds the focused list box.
  h.page.focused = 5;
  h.page.described.set(5, {
    backendNodeId: 5,
    shadowRoots: [{ backendNodeId: 6, shadowRootType: 'closed' }],
  });
  h.page.shadowFocus.set(6, 7);
  h.page.native.set(7, 'list box');
  for (const key of [' ', 'Enter', 'ArrowDown', 'Alt+ArrowDown', 'a']) {
    assert.equal((await h.run({ action: 'press', key })).code, 'BROWSER_ACTION_FAILED', key);
  }
  assert.deepEqual(h.keys(), []);
  assert.equal((await h.run({ action: 'press', key: 'Shift+Tab' })).status, 'ok');
  assert.equal((await h.run({ action: 'press', key: 'Escape' })).status, 'ok');
  assert.equal(h.keys().length, 6);

  h.page.focused = 4;
  h.page.native.set(4, 'picker');
  const typed = await h.run({ action: 'type', ref: 'e1', text: 'Ada' });
  assert.equal(typed.code, 'BROWSER_ACTION_FAILED');
  assert.ok(!h.commands().some(({ method }) => method === 'Input.insertText'));
});

// Catches: a key that opens a focused picker field's picker (Space, Enter, F4, Alt with an
// arrow), and a refusal of the digits, arrows and deletes that edit a date or time field.
test('a focused picker field takes every key but those that open its picker', async () => {
  const h = await opened();
  h.page.native.set(1, 'picker');
  for (const key of [' ', 'Space', 'Enter', 'F4', 'Alt+ArrowDown', 'Alt+ArrowUp']) {
    assert.equal((await h.run({ action: 'press', key })).code, 'BROWSER_ACTION_FAILED', key);
  }
  assert.deepEqual(h.keys(), []);
  for (const key of ['1', 'ArrowUp', 'ArrowDown', 'ArrowRight', 'Backspace', 'Tab']) {
    assert.equal((await h.run({ action: 'press', key })).status, 'ok', key);
  }
});

/** A page with a source (e1, centered at 60,40) and a target (e2, centered at 260,240). */
const dragPage = async () => {
  const h = await opened();
  h.page.nodes = [root('s', 't'), ax('s', 'listitem', 'Card', 3), ax('t', 'list', 'Done', 4)];
  h.page.boxes.set(3, [10, 20, 100, 40]);
  h.page.boxes.set(4, [210, 220, 100, 40]);
  await h.run({ action: 'snapshot', ref: null });
  return h;
};
const DRAG = { action: 'drag', ref: 'e1', to_ref: 'e2' };
const MOVES = [100, 140, 180, 220, 260].map((x) => [x, x - 20]);

// Catches: a pointer drag that releases with no move between, moves without the button held,
// or lets go anywhere but the target, and interception left on after it.
test('a pointer drag presses at the source, moves with the button held and releases at the target', async () => {
  const h = await dragPage();
  assert.equal((await h.run(DRAG)).status, 'ok');
  assert.deepEqual(h.input(), [
    ['MouseEvent', 'mouseMoved', 60, 40],
    ['intercept', true],
    ['MouseEvent', 'mousePressed', 60, 40],
    ...MOVES.map(([x, y]) => ['MouseEvent', 'mouseMoved', x, y]),
    ['MouseEvent', 'mouseReleased', 260, 240],
    ['intercept', false],
  ]);
  const held = h
    .mouse()
    .filter(({ params }) => params.type === 'mouseMoved')
    .slice(1);
  assert.ok(held.every(({ params }) => params.buttons === 1 && params.button === 'left'));
});

// Catches: an HTML drag finished with mouse events, which Chromium never drops; a drop that
// carries file paths; a mouse release after the drop; interception left on.
test('a drag the page starts goes on as drag events and drops only its own data', async () => {
  const h = await dragPage();
  const items = [{ mimeType: 'text/plain', data: 'card-1' }];
  h.page.onInput = (method, params, debuggerApi) => {
    if (method !== 'Input.dispatchMouseEvent' || params.buttons !== 1) return;
    if (params.type !== 'mouseMoved' || h.page.dragStarted) return;
    h.page.dragStarted = true;
    const data = { items, files: ['/Users/someone/secret.txt'], dragOperationsMask: 1 };
    setImmediate(() => debuggerApi.emit('message', {}, 'Input.dragIntercepted', { data }, ''));
  };
  assert.equal((await h.run(DRAG)).status, 'ok');
  const [first, ...rest] = MOVES;
  assert.deepEqual(h.input(), [
    ['MouseEvent', 'mouseMoved', 60, 40],
    ['intercept', true],
    ['MouseEvent', 'mousePressed', 60, 40],
    ['MouseEvent', 'mouseMoved', ...first],
    ['DragEvent', 'dragEnter', ...first],
    ...rest.map(([x, y]) => ['DragEvent', 'dragOver', x, y]),
    ['DragEvent', 'drop', 260, 240],
    ['intercept', false],
  ]);
  const drop = h.commands().find(({ params }) => params?.type === 'drop');
  assert.deepEqual(drop.params.data, { items, dragOperationsMask: 1 });
  assert.equal(h.fake.windows[0].webContents.debugger.listenerCount('message'), 1);
});

// Catches: a drag left open when it fails once the button is down (a move or a drag event the
// browser refused, a hand-over that never came), so the page's next operation inherits a held
// button or an open drag; a cancel that fails in turn hiding why the drag failed; interception
// or its listener left behind.
test('a drag that fails once the button is down is released or cancelled, and says why', async () => {
  const debuggerOf = (h) => h.fake.windows[0].webContents.debugger;
  const pointer = await dragPage();
  pointer.page.onInput = (method, params) => {
    if (params.type === 'mouseMoved' && params.x === MOVES[1][0]) throw new Error('refused');
  };
  assert.equal((await pointer.run(DRAG)).code, 'BROWSER_ACTION_FAILED');
  assert.deepEqual(pointer.input().slice(-3), [
    ['MouseEvent', 'mouseMoved', 60, 40],
    ['MouseEvent', 'mouseReleased', 60, 40],
    ['intercept', false],
  ]);

  const over = await dragPage();
  over.page.onInput = (method, params, debuggerApi) => {
    if (params.type === 'dragOver') throw new Error('refused');
    if (params.type !== 'mouseMoved' || params.buttons !== 1) return;
    over.page.dragStarted = true;
    debuggerApi.emit(
      'message',
      {},
      'Input.dragIntercepted',
      { data: { items: [], dragOperationsMask: 1 } },
      ''
    );
  };
  assert.equal((await over.run(DRAG)).code, 'BROWSER_ACTION_FAILED');
  assert.deepEqual(over.input().slice(-2), [
    ['DragEvent', 'dragCancel', ...MOVES[1]],
    ['intercept', false],
  ]);

  const unhanded = await dragPage();
  unhanded.page.onInput = (method, params) => {
    if (params.type === 'mouseMoved' && params.buttons === 1) unhanded.page.dragStarted = true;
    if (params.type === 'dragCancel') throw new Error('refused');
  };
  const failed = await unhanded.run(DRAG);
  assert.match(failed.message, /did not hand over/);
  assert.deepEqual(unhanded.input().slice(-2), [
    ['DragEvent', 'dragCancel', ...MOVES[0]],
    ['intercept', false],
  ]);
  for (const h of [pointer, over, unhanded])
    assert.equal(debuggerOf(h).listenerCount('message'), 1);
});

// Catches: a drag the browser handed over finished as a pointer drag, reported done with no
// drop, because a page capture listener stopped its dragstart before the engine's watch saw it.
test('a handed-over drag is dropped even when the page hides its dragstart', async () => {
  const h = await dragPage();
  h.page.onInput = (method, params, debuggerApi) => {
    if (params.type !== 'mouseMoved' || params.buttons !== 1 || h.page.handed) return;
    h.page.handed = true;
    debuggerApi.emit(
      'message',
      {},
      'Input.dragIntercepted',
      { data: { items: [], dragOperationsMask: 1 } },
      ''
    );
  };
  assert.equal((await h.run(DRAG)).status, 'ok');
  const drags = h.input().filter(([kind]) => kind === 'DragEvent');
  assert.deepEqual(
    drags.map(([, type]) => type),
    ['dragEnter', 'dragOver', 'dragOver', 'dragOver', 'dragOver', 'drop']
  );
  assert.ok(!h.input().some(([, type]) => type === 'mouseReleased'));
});

// Catches: a press on a covered source or a list box, a drag toward a covered target or one off
// the screen, each sending input before it is refused.
test('a drag is refused before any input when it could not land where it aims', async () => {
  const h = await dragPage();
  for (const node of [3, 4]) {
    h.page.covered = new Set([node]);
    const refused = await h.run(DRAG);
    assert.match(refused.message, /Another element covers this one/, `node ${node}`);
  }
  h.page.covered = new Set();
  h.page.native.set(3, 'list box');
  assert.equal((await h.run(DRAG)).code, 'BROWSER_ACTION_FAILED');
  h.page.native.delete(3);
  h.page.boxes.set(4, [210, 900, 100, 40]);
  assert.match((await h.run(DRAG)).message, /do not fit on the screen together/);
  assert.deepEqual(h.input(), []);
});

// Catches: a drag let go on whatever came to cover the target during it: a pointer drag must go
// back and release where it began, an HTML drag must be cancelled, never dropped.
test('a target covered during the drag gets no release or drop', async () => {
  const h = await dragPage();
  h.page.onInput = (method, params) => {
    if (params.type === 'mousePressed') h.page.covered = new Set([3, 4]);
  };
  const pointer = await h.run(DRAG);
  assert.match(pointer.message, /Another element covers this one/);
  assert.deepEqual(h.input().slice(-3), [
    ['MouseEvent', 'mouseMoved', 60, 40],
    ['MouseEvent', 'mouseReleased', 60, 40],
    ['intercept', false],
  ]);

  const html = await dragPage();
  html.page.onInput = (method, params, debuggerApi) => {
    if (params.type !== 'mouseMoved' || params.buttons !== 1 || html.page.dragStarted) return;
    html.page.dragStarted = true;
    html.page.covered = new Set([4]);
    const data = { items: [], dragOperationsMask: 1 };
    setImmediate(() => debuggerApi.emit('message', {}, 'Input.dragIntercepted', { data }, ''));
  };
  const cancelled = await html.run(DRAG);
  assert.match(cancelled.message, /Another element covers this one/);
  assert.deepEqual(html.input().slice(-2), [
    ['DragEvent', 'dragCancel', 260, 240],
    ['intercept', false],
  ]);
  assert.ok(!html.input().some(([, type]) => type === 'drop'));
});
