import { z } from 'zod';

import type { createLocalBackendClient } from '../localBackend/client';
import { IdSchema } from '../ipc/schemas/workspaceSettings';

/** The runtime's limit on a reason, the same as on what the composer sends with an approval. */
const RATING_REASON_MAX_LENGTH = 8_000;
/** The chat's wait: each route is one store transaction. */
const RATING_REQUEST_TIMEOUT_MS = 30_000;

/** The rating to hold now; null takes it back. Only a bad one carries the user's reason. */
export const SuggestionRateRequestSchema = z
  .object({
    suggestionId: IdSchema,
    rating: z
      .discriminatedUnion('kind', [
        z.object({ kind: z.literal('good') }).strict(),
        z
          .object({
            kind: z.literal('bad'),
            reason: z.string().trim().min(1).max(RATING_REASON_MAX_LENGTH).nullable(),
          })
          .strict(),
      ])
      .nullable(),
  })
  .strict();

export type SuggestionRateRequest = z.infer<typeof SuggestionRateRequestSchema>;

const RatingViewSchema = z
  .object({
    rating: z.enum(['good', 'bad']).nullable(),
    reason: z.string().min(1).nullable(),
    deletable_todo_id: z.string().min(1).nullable(),
  })
  .strict()
  .transform(({ rating, reason, deletable_todo_id }) => ({
    rating:
      rating === null
        ? null
        : rating === 'good'
          ? ({ kind: 'good' } as const)
          : ({ kind: 'bad', reason } as const),
    deletableTodoId: deletable_todo_id,
  }));

/** A suggestion's rating, and the TODO a bad rating may delete; null when it has none. */
export type SuggestionRatingView = z.output<typeof RatingViewSchema>;

type RequestJson = ReturnType<typeof createLocalBackendClient>['requestJson'];

export function createSuggestionRatingFetcher(params: {
  requestJson: RequestJson;
  getUserId: () => string | null;
}): {
  read: (suggestionId: string) => Promise<SuggestionRatingView>;
  rate: (request: SuggestionRateRequest) => Promise<SuggestionRatingView>;
} {
  const ratingPath = (suggestionId: string): string => {
    const userId = params.getUserId();
    if (!userId) throw new Error('Missing authenticated user id.');
    return `/v1/agents/users/${encodeURIComponent(userId)}/suggestions/${encodeURIComponent(
      suggestionId
    )}/rating`;
  };
  return {
    read: async (suggestionId) =>
      RatingViewSchema.parse(
        await params.requestJson<unknown>({
          path: ratingPath(suggestionId),
          method: 'GET',
          timeoutMs: RATING_REQUEST_TIMEOUT_MS,
        })
      ),
    rate: async ({ suggestionId, rating }) =>
      RatingViewSchema.parse(
        await params.requestJson<unknown>({
          path: ratingPath(suggestionId),
          method: 'PUT',
          body:
            rating === null
              ? { rating: null }
              : rating.kind === 'good'
                ? { rating: 'good' }
                : { rating: 'bad', reason: rating.reason },
          timeoutMs: RATING_REQUEST_TIMEOUT_MS,
        })
      ),
  };
}
