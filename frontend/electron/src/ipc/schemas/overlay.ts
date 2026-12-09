/**
 * Zod schemas for the overlay IPC payloads.
 *
 * Shapes mirror `SubmitApprovalDecisionPayload` in
 * `actions/actionApprovalDecisionFetch.ts`.
 */

import { z } from 'zod';

import { OVERLAY_APPROVAL_DECISIONS } from '../../actions/actionApprovalDecisionFetch';
import { CanonicalIdentitySchema } from '../../actions/actionContracts';
import { ActionCommentaryFilePathSchema, ActionCommentaryFileRequestSchema } from './actionFiles';
import { MAX_PATH_LENGTH } from './limits';
import { IdSchema } from './workspaceSettings';

export const SubmitApprovalDecisionPayloadSchema = z
  .object({
    actionId: IdSchema,
    processId: IdSchema,
    approvalSessionId: IdSchema,
    toolRequestId: IdSchema,
    decision: z.enum(OVERLAY_APPROVAL_DECISIONS),
  })
  .strict();

/**
 * The work a panel hands to the main window: an Action, a suggestion no Action took up yet, with
 * one of the suggestion's files to preview when its chip was pressed, or a TODO the panel added.
 */
export const OverlayOpenTaskRequestSchema = z
  .object({
    kind: z.enum(['action', 'suggestion', 'todo']),
    id: CanonicalIdentitySchema,
    file: z.string().min(1).max(MAX_PATH_LENGTH).optional(),
    fileStep: ActionCommentaryFileRequestSchema.shape.stepId.optional(),
  })
  .strict()
  .refine(
    (request) =>
      request.fileStep === undefined ||
      (request.kind === 'action' && ActionCommentaryFilePathSchema.safeParse(request.file).success),
    'a frozen file must belong to an Action'
  );

export type OverlayOpenTaskRequest = z.infer<typeof OverlayOpenTaskRequestSchema>;

/** The main window's request to show a suggestion in a panel. */
export const SuggestionOverlayOpenRequestSchema = z
  .object({
    suggestionId: CanonicalIdentitySchema,
    initialUiState: z.object({ expand: z.boolean().optional() }).strict().nullable().optional(),
    fromStart: z.boolean().optional(),
  })
  .strict();

export type SuggestionOverlayOpenRequest = z.infer<typeof SuggestionOverlayOpenRequestSchema>;
