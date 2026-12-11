import { z } from 'zod';

import { LocalBackendRequestError, type createLocalBackendClient } from '../localBackend/client';

const ReadyIdSchema = z.string().regex(/^[A-Za-z0-9_-]+$/);
export const ReadyItemRequestSchema = z.object({ id: ReadyIdSchema }).strict();

const ReadyItemSchema = z
  .object({
    id: ReadyIdSchema,
    title: z.string().min(1),
    filename: z.string().min(1),
    expires_at: z.string().datetime({ offset: true }),
  })
  .strict();
const ReadyListSchema = z.object({ items: z.array(ReadyItemSchema) }).strict();
const AdoptionSchema = z.object({ todo_id: ReadyIdSchema }).strict();
const ENCODED_FILENAME = /^attachment; filename\*=UTF-8''(.+)$/;
const MAX_READY_FILE_BYTES = 20 * 1024 * 1024;
const READY_REQUEST_TIMEOUT_MS = 30_000;

export type ReadyItem = z.infer<typeof ReadyItemSchema>;
export type ReadyItemRequest = z.infer<typeof ReadyItemRequestSchema>;

export function createReadyFetcher({
  client,
  getUserId,
}: {
  client: ReturnType<typeof createLocalBackendClient>;
  getUserId: () => string | null;
}) {
  const forOwner = async <T>(request: (userPath: string) => Promise<T>): Promise<T> => {
    const owner = getUserId();
    if (!owner) throw new Error('Missing authenticated user id.');
    const result = await request(`/v1/agents/users/${encodeURIComponent(owner)}`);
    if (getUserId() !== owner) throw new Error('Local owner changed.');
    return result;
  };
  const ifFound = async <T>(request: () => Promise<T>): Promise<T | null> => {
    try {
      return await request();
    } catch (error) {
      if (error instanceof LocalBackendRequestError && error.status === 404) return null;
      throw error;
    }
  };
  const itemPath = (path: string, id: string) =>
    `${path}/ready/suggestions/${encodeURIComponent(id)}`;
  const adoptedPath = (path: string, id: string) =>
    `${path}/todos/${encodeURIComponent(id)}/ready-file`;
  const readFile = (path: string) =>
    client.requestBytes(
      { path, method: 'GET', timeoutMs: READY_REQUEST_TIMEOUT_MS },
      MAX_READY_FILE_BYTES
    );
  return {
    listReady: () =>
      forOwner(async (path) => {
        const response = await client.requestJson<unknown>({
          path: `${path}/ready/suggestions`,
          method: 'GET',
          timeoutMs: READY_REQUEST_TIMEOUT_MS,
        });
        return ReadyListSchema.parse(response).items;
      }),
    readReadyFile: ({ id }: ReadyItemRequest) =>
      ifFound(() => forOwner((path) => readFile(`${itemPath(path, id)}/file`))),
    adoptReady: ({ id }: ReadyItemRequest) =>
      ifFound(() =>
        forOwner(async (path) => {
          const response = await client.requestJson<unknown>({
            path: `${itemPath(path, id)}/adopt`,
            method: 'POST',
            timeoutMs: READY_REQUEST_TIMEOUT_MS,
          });
          return AdoptionSchema.parse(response).todo_id;
        })
      ),
    discardReady: ({ id }: ReadyItemRequest) =>
      forOwner((path) =>
        client.requestJson<void>({
          path: itemPath(path, id),
          method: 'DELETE',
          timeoutMs: READY_REQUEST_TIMEOUT_MS,
        })
      ),
    readAdoptedFileName: ({ id }: ReadyItemRequest) =>
      ifFound(() =>
        forOwner(async (path) => {
          const headers = await client.requestHeaders({
            path: adoptedPath(path, id),
            method: 'HEAD',
            timeoutMs: READY_REQUEST_TIMEOUT_MS,
          });
          const filename = ENCODED_FILENAME.exec(headers.get('Content-Disposition') ?? '')?.[1];
          if (!filename) throw new Error('The reviewed file has no filename.');
          return decodeURIComponent(filename);
        })
      ),
    downloadAdoptedFile: ({ id }: ReadyItemRequest) =>
      ifFound(() => forOwner((path) => readFile(adoptedPath(path, id)))),
  };
}

export type ReadyBridge = ReturnType<typeof createReadyFetcher>;
