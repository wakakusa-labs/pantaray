import { z } from 'zod';

import type { MainContext } from '../context';
import type { IpcRegistrar } from '../registrar';
import { parseInput } from '../schemas/error';
import { IdSchema } from '../schemas/workspaceSettings';
import { SuggestionRateRequestSchema } from '../../suggestions/suggestionRating';

const SuggestionReadRequestSchema = z.object({ suggestionId: IdSchema }).strict();

/**
 * The main window reads a suggestion into main's record, the one Overlay panels read too, and
 * from then on hears each change to it on `suggestion:snapshot`. No panel opens.
 *
 * Every view of a suggestion's content in the main window reads it here, so a read is the user
 * opening it, which checks off a TODO that opening completes. A popup reads through its own
 * bootstrap and opens nothing.
 */
export function registerSuggestionHandlers(ctx: MainContext, registrar: IpcRegistrar): void {
  registrar.handle('suggestion:read', async (_event, request) => {
    const { suggestionId } = parseInput(SuggestionReadRequestSchema, 'suggestion:read', request);
    const subjectId = ctx.actions.getCurrentSubjectId();
    if (subjectId === null) throw new Error('Missing authenticated user id.');
    const bootstrap = await ctx.overlay.resolveOverlayBootstrap(suggestionId);
    // An owner change cleared main's records; the previous owner's suggestion must not return.
    if (ctx.actions.getCurrentSubjectId() !== subjectId) throw new Error('Local owner changed.');
    if (bootstrap === null) throw new Error('Suggestion bootstrap is unavailable.');
    // The content shows either way; a TODO left unchecked is the user's to check.
    ctx.todos.openSuggestion(suggestionId).catch((error: unknown) => {
      console.error('Failed to record that a suggestion was opened:', error);
    });
    return ctx.overlay.adoptSuggestionSnapshot(bootstrap.snapshot);
  });

  // Either window: the rating is the backend's alone, read where the suggestion shows.
  registrar.handle('suggestion:readRating', async (_event, request) => {
    const { suggestionId } = parseInput(
      SuggestionReadRequestSchema,
      'suggestion:readRating',
      request
    );
    return ctx.suggestionRatings.read(suggestionId);
  });
  registrar.handle('suggestion:rate', async (_event, request) =>
    ctx.suggestionRatings.rate(parseInput(SuggestionRateRequestSchema, 'suggestion:rate', request))
  );
}
