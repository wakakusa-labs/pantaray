import { z } from 'zod';

import { LocalBackendRequestError, type createLocalBackendClient } from '../localBackend/client';
import { CanonicalIdentitySchema } from './actionContracts';
import { ACTION_CONVERSATION_REQUEST_TIMEOUT_MS } from './actionFetch';

const FeedbackPathIdSchema = CanonicalIdentitySchema.refine(
  (id) => id !== '.' && id !== '..' && !id.includes('/') && !id.includes('\\'),
  'expected a path segment'
);

export const ActionFeedbackActionSchema = z.object({ actionId: FeedbackPathIdSchema }).strict();
export const ActionFeedbackRevisionSchema = ActionFeedbackActionSchema.extend({
  processId: FeedbackPathIdSchema,
});
export const ActionFeedbackFileSchema = ActionFeedbackRevisionSchema.extend({
  fileIndex: z.number().int().nonnegative(),
});

const FeedbackResultSchema = z
  .object({
    process_id: FeedbackPathIdSchema,
    feedback_step_id: z.string().min(1),
    expires_at: z.string().datetime({ offset: true }),
    answer: z.string().nullable(),
    notes: z
      .string()
      .refine((notes) => notes.trim().length > 0)
      .optional(),
    files: z.array(
      z.object({ file_index: z.number().int().nonnegative(), name: z.string().min(1) })
    ),
  })
  .strict();

// The local backend's MAX_DOCUMENT_BYTES applies to the entire verified package.
const MAX_FILE_BYTES = 20 * 1024 * 1024;

export type ActionFeedbackResult = z.infer<typeof FeedbackResultSchema>;
export type ActionFeedbackAction = z.infer<typeof ActionFeedbackActionSchema>;
export type ActionFeedbackRevision = z.infer<typeof ActionFeedbackRevisionSchema>;
export type ActionFeedbackFile = z.infer<typeof ActionFeedbackFileSchema>;

export function createActionFeedbackFetcher({
  client,
  getUserId,
}: {
  client: ReturnType<typeof createLocalBackendClient>;
  getUserId: () => string | null;
}) {
  const readForOwner = async <T>(
    actionId: string,
    request: (basePath: string) => Promise<T>
  ): Promise<T | null> => {
    const userId = getUserId();
    if (!userId) throw new Error('Missing authenticated user id.');
    let result: T | null;
    try {
      result = await request(
        `/v1/agents/users/${encodeURIComponent(userId)}/actions/${encodeURIComponent(actionId)}/feedback-result`
      );
    } catch (error) {
      if (!(error instanceof LocalBackendRequestError && error.status === 404)) throw error;
      result = null;
    }
    if (getUserId() !== userId) throw new Error('Local owner changed.');
    return result;
  };
  const timeoutMs = ACTION_CONVERSATION_REQUEST_TIMEOUT_MS;

  return {
    readFeedbackResult: ({
      actionId,
    }: ActionFeedbackAction): Promise<ActionFeedbackResult | null> =>
      readForOwner(actionId, async (path) =>
        FeedbackResultSchema.parse(
          await client.requestJson<unknown>({ path, method: 'GET', timeoutMs })
        )
      ),
    downloadFeedbackFile: ({
      actionId,
      processId,
      fileIndex,
    }: ActionFeedbackFile): Promise<ArrayBuffer | null> =>
      readForOwner(actionId, (basePath) =>
        client.requestBytes(
          {
            path: `${basePath}/${encodeURIComponent(processId)}/files/${fileIndex}`,
            method: 'GET',
            timeoutMs,
          },
          MAX_FILE_BYTES
        )
      ),
    discardFeedbackResult: async ({
      actionId,
      processId,
    }: ActionFeedbackRevision): Promise<void> => {
      await readForOwner(actionId, (basePath) =>
        client.requestJson<void>({
          path: `${basePath}/${encodeURIComponent(processId)}`,
          method: 'DELETE',
          timeoutMs,
        })
      );
    },
  };
}
