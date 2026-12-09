import type { ActionCommentaryFileRequest } from '../ipc/schemas/actionFiles';
import { LocalBackendRequestError, type createLocalBackendClient } from '../localBackend/client';
import { buildActionFileUrl } from '../protocol/actionFileUrl';
import type { HtmlPreviewPdfs } from '../render/htmlPreview';

import type { ActionFileReadResult } from './actionFileAccess';
import { ACTION_CONVERSATION_REQUEST_TIMEOUT_MS } from './actionFetch';
import { commentaryDocumentFormat } from './pantarayFileLinks';

const MAX_DOCUMENT_BYTES = 20 * 1024 * 1024;
const NOT_FOUND = { kind: 'unavailable', reason: 'not_found' } as const;

export function commentaryPreviewKey(
  owner: string,
  { actionId, stepId, path }: ActionCommentaryFileRequest
): string {
  return JSON.stringify([owner, actionId, stepId, path]);
}

export function createActionCommentaryPreview({
  client,
  getUserId,
  pdfs,
}: {
  client: ReturnType<typeof createLocalBackendClient>;
  getUserId: () => string | null;
  pdfs: HtmlPreviewPdfs;
}) {
  return async (request: ActionCommentaryFileRequest): Promise<ActionFileReadResult> => {
    const owner = getUserId();
    const format = commentaryDocumentFormat(request.path);
    if (owner === null || format === null) return NOT_FOUND;
    try {
      const bytes = await client.requestBytes(
        {
          path: `/v1/agents/users/${encodeURIComponent(owner)}/actions/${encodeURIComponent(request.actionId)}/commentary-files/read`,
          method: 'POST',
          body: { step_id: request.stepId, link_path: request.path },
          timeoutMs: ACTION_CONVERSATION_REQUEST_TIMEOUT_MS,
        },
        MAX_DOCUMENT_BYTES
      );
      if (getUserId() !== owner) return NOT_FOUND;
      const renderId = await pdfs.prepareCaptured(
        bytes,
        format,
        commentaryPreviewKey(owner, request)
      );
      if (renderId === null || getUserId() !== owner) return NOT_FOUND;
      const target = { kind: 'action', id: request.actionId } as const;
      return {
        kind: 'pdf',
        url: buildActionFileUrl(target, request.path, renderId, request.stepId),
      };
    } catch (error) {
      if (!(error instanceof LocalBackendRequestError && error.status === 404)) {
        console.error('Failed to prepare a frozen commentary preview', error);
      }
      return NOT_FOUND;
    }
  };
}
