const assert = require('assert');
const { test } = require('node:test');

const { registerSuggestionHandlers } = require('../electron/dist/ipc/handlers/suggestion.js');
const {
  createSuggestionRatingFetcher,
} = require('../electron/dist/suggestions/suggestionRating.js');

const SNAPSHOT = { suggestionId: 'sug-1', suggestionText: 'Draft the reply', lastSequence: 4 };

function register({ subject, resolveOverlayBootstrap, openSuggestion = async () => undefined }) {
  const handlers = new Map();
  const adopted = [];
  registerSuggestionHandlers(
    {
      actions: { getCurrentSubjectId: () => subject.id },
      todos: { openSuggestion },
      overlay: {
        resolveOverlayBootstrap,
        adoptSuggestionSnapshot: (snapshot) => {
          adopted.push(snapshot);
          return { ...snapshot, adopted: true };
        },
      },
    },
    { handle: (channel, handler) => handlers.set(channel, handler) }
  );
  return {
    adopted,
    read: (payload) => handlers.get('suggestion:read')({ sender: { id: 1 } }, payload),
  };
}

test('suggestion:read stores the persisted snapshot for the same owner and returns the record', async () => {
  const requested = [];
  const { adopted, read } = register({
    subject: { id: 'user-1' },
    resolveOverlayBootstrap: async (suggestionId) => {
      requested.push(suggestionId);
      return { suggestionId, snapshot: SNAPSHOT, lastSequence: 4, liveResume: { kind: 'none' } };
    },
  });

  assert.deepEqual(await read({ suggestionId: ' sug-1 ' }), { ...SNAPSHOT, adopted: true });
  assert.deepEqual(requested, ['sug-1']);
  assert.deepEqual(adopted, [SNAPSHOT]);
  for (const invalid of [{ suggestionId: '' }, { suggestionId: 'sug-1', extra: true }, null]) {
    await assert.rejects(read(invalid), (error) => error?.name === 'IpcValidationError');
  }
  assert.equal(requested.length, 1);
});

test('suggestion:read records the opening, and shows the content when recording it fails', async () => {
  const opened = [];
  const { read } = register({
    subject: { id: 'user-1' },
    resolveOverlayBootstrap: async (suggestionId) => ({
      suggestionId,
      snapshot: SNAPSHOT,
      lastSequence: 4,
    }),
    openSuggestion: async (suggestionId) => {
      opened.push(suggestionId);
      throw new Error('backend unavailable');
    },
  });

  assert.deepEqual(await read({ suggestionId: 'sug-1' }), { ...SNAPSHOT, adopted: true });
  assert.deepEqual(opened, ['sug-1']);
});

test('suggestion:read stores nothing when the owner changed during the read', async () => {
  const subject = { id: 'user-1' };
  let resolveRead;
  const opened = [];
  const { adopted, read } = register({
    subject,
    resolveOverlayBootstrap: () =>
      new Promise((resolve) => {
        resolveRead = resolve;
      }),
    openSuggestion: async (suggestionId) => {
      opened.push(suggestionId);
    },
  });
  const result = read({ suggestionId: 'sug-1' });
  subject.id = 'user-2';
  resolveRead({ suggestionId: 'sug-1', snapshot: SNAPSHOT, lastSequence: 4 });

  await assert.rejects(result, /Local owner changed/);
  assert.deepEqual(adopted, []);
  assert.deepEqual(opened, []);
});

test('suggestion:rate passes a rating on, and refuses a reason that is not on bad', async () => {
  const handlers = new Map();
  const rated = [];
  registerSuggestionHandlers(
    {
      suggestionRatings: {
        rate: async (request) => {
          rated.push(request);
          return { rating: request.rating, deletableTodoId: null };
        },
      },
    },
    { handle: (channel, handler) => handlers.set(channel, handler) }
  );
  const rate = (payload) => handlers.get('suggestion:rate')({ sender: { id: 1 } }, payload);

  await rate({ suggestionId: 'sug-1', rating: { kind: 'bad', reason: ' Not mine ' } });
  await rate({ suggestionId: 'sug-1', rating: null });
  for (const rating of [
    { kind: 'good', reason: 'Useful' },
    { kind: 'bad', reason: '   ' },
    { kind: 'bad' },
    { kind: 'great' },
  ]) {
    await assert.rejects(
      rate({ suggestionId: 'sug-1', rating }),
      (error) => error?.name === 'IpcValidationError'
    );
  }
  assert.deepEqual(rated, [
    { suggestionId: 'sug-1', rating: { kind: 'bad', reason: 'Not mine' } },
    { suggestionId: 'sug-1', rating: null },
  ]);
});

test('the rating fetcher sends the runtime its body and reads back its view', async () => {
  const requests = [];
  const ratings = createSuggestionRatingFetcher({
    getUserId: () => 'user-1',
    requestJson: async (request) => {
      requests.push(request);
      return { rating: 'bad', reason: 'Not mine', deletable_todo_id: 'todo-1' };
    },
  });

  const view = await ratings.rate({
    suggestionId: 'sug/1',
    rating: { kind: 'bad', reason: 'Not mine' },
  });
  await ratings.rate({ suggestionId: 'sug-1', rating: { kind: 'good' } });
  await ratings.rate({ suggestionId: 'sug-1', rating: null });

  assert.deepEqual(view, {
    rating: { kind: 'bad', reason: 'Not mine' },
    deletableTodoId: 'todo-1',
  });
  assert.deepEqual(
    requests.map(({ path, method, body }) => [path, method, body]),
    [
      [
        '/v1/agents/users/user-1/suggestions/sug%2F1/rating',
        'PUT',
        { rating: 'bad', reason: 'Not mine' },
      ],
      ['/v1/agents/users/user-1/suggestions/sug-1/rating', 'PUT', { rating: 'good' }],
      ['/v1/agents/users/user-1/suggestions/sug-1/rating', 'PUT', { rating: null }],
    ]
  );
});
