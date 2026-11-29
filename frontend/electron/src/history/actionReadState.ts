import { randomUUID } from 'crypto';
import fs from 'fs';
import path from 'path';
import { z } from 'zod';

import { resolveScopedSettingsPath } from '../settings/scope';

const ACTION_READ_STATE_FILE_NAME = 'action-read-state.json';
const ACTION_READ_STATE_VERSION = 1;
const ACTION_READ_STATE_MAX_ENTRIES = 1_000;

const canonicalIdentitySchema = z
  .string()
  .refine((value) => value.length > 0 && value === value.trim());
const ActionReadStateEntrySchema = z
  .object({
    action_id: canonicalIdentitySchema,
    completion_event_id: canonicalIdentitySchema,
  })
  .strict();
const ActionReadStateFileSchema = z
  .object({
    version: z.literal(ACTION_READ_STATE_VERSION),
    entries: z.array(ActionReadStateEntrySchema).max(ACTION_READ_STATE_MAX_ENTRIES),
    // Set once the completions that ended before the TODO rows showed unread were recorded.
    todo_baseline: z.literal(true).optional(),
  })
  .strict()
  .refine(
    ({ entries }) => new Set(entries.map((entry) => entry.action_id)).size === entries.length
  );

type ActionReadStateEntry = z.infer<typeof ActionReadStateFileSchema>['entries'][number];
type ActionReadStateFile = { entries: ActionReadStateEntry[]; todoBaseline: boolean };

export const ActionCompletionViewedRequestSchema = z
  .object({
    subjectId: canonicalIdentitySchema,
    actionId: canonicalIdentitySchema,
    completionEventId: canonicalIdentitySchema,
  })
  .strict();
export type ActionCompletionViewedRequest = z.infer<typeof ActionCompletionViewedRequestSchema>;

/** One conversation's latest completion. */
export type ActionCompletion = { actionId: string; completionEventId: string };

type ActionReadStateScope = ActionReadStateFile & { subjectId: string; path: string };

export type ActionReadState = {
  setSubject: (userId: string | null) => void;
  snapshotCompletionUnread: () => (actionId: string, completionEventId: string | null) => boolean;
  markCompletionViewed: (request: ActionCompletionViewedRequest) => void;
  /** The subject's completions from before the TODO rows showed unread are not recorded yet. */
  todoBaselinePending: (subjectId: string) => boolean;
  /**
   * Records every TODO conversation's completion at the first TODO read as seen, once per
   * subject, so only what ends after it makes a row unread.
   */
  recordTodoBaseline: (subjectId: string, completions: readonly ActionCompletion[]) => void;
};

const EMPTY_FILE: ActionReadStateFile = { entries: [], todoBaseline: false };

function readStateFile(settingsPath: string): ActionReadStateFile {
  let serialized: string;
  try {
    serialized = fs.readFileSync(settingsPath, 'utf8');
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === 'ENOENT') return EMPTY_FILE;
    throw error;
  }
  try {
    const result = ActionReadStateFileSchema.safeParse(JSON.parse(serialized));
    return result.success
      ? { entries: result.data.entries, todoBaseline: result.data.todo_baseline === true }
      : EMPTY_FILE;
  } catch (error) {
    if (error instanceof SyntaxError) return EMPTY_FILE;
    throw error;
  }
}

function writeStateAtomically(settingsPath: string, state: ActionReadStateFile): void {
  const temporaryPath = path.join(
    path.dirname(settingsPath),
    `.${path.basename(settingsPath)}.${process.pid}.${randomUUID()}.tmp`
  );
  const payload = JSON.stringify({
    version: ACTION_READ_STATE_VERSION,
    entries: state.entries,
    ...(state.todoBaseline ? { todo_baseline: true } : {}),
  });
  let fileDescriptor: number | null = null;
  try {
    fileDescriptor = fs.openSync(temporaryPath, 'wx', 0o600);
    fs.writeFileSync(fileDescriptor, payload, 'utf8');
    fs.fsyncSync(fileDescriptor);
    fs.closeSync(fileDescriptor);
    fileDescriptor = null;
    fs.renameSync(temporaryPath, settingsPath);
  } catch (error) {
    if (fileDescriptor !== null) {
      try {
        fs.closeSync(fileDescriptor);
      } catch {
        // Preserve the write failure that owns this cleanup path.
      }
    }
    try {
      fs.unlinkSync(temporaryPath);
    } catch {
      // Preserve the write failure that owns this cleanup path.
    }
    throw error;
  }
}

/** `seen` recorded as the latest viewed, newest last, keeping the newest entries only. */
function withViewed(
  entries: ActionReadStateEntry[],
  seen: readonly ActionCompletion[]
): ActionReadStateEntry[] {
  const seenIds = new Set(seen.map((completion) => completion.actionId));
  // Design limit: a TODO whose entry falls past the cap reads as unread again; raise the cap when
  // the TODO conversations with a completion approach it.
  return [
    ...entries.filter((current) => !seenIds.has(current.action_id)),
    ...seen.map(({ actionId, completionEventId }) => ({
      action_id: actionId,
      completion_event_id: completionEventId,
    })),
  ].slice(-ACTION_READ_STATE_MAX_ENTRIES);
}

export function createActionReadState(params: { userDataDir: string }): ActionReadState {
  let scope: ActionReadStateScope | null = null;
  const subjectScope = (subjectId: string): ActionReadStateScope => {
    if (scope === null || scope.subjectId !== subjectId) {
      throw new Error('Action read state subject does not match the authenticated subject.');
    }
    return scope;
  };
  const save = (target: ActionReadStateScope, next: ActionReadStateFile): void => {
    writeStateAtomically(target.path, next);
    target.entries = next.entries;
    target.todoBaseline = next.todoBaseline;
  };

  return {
    setSubject: (userId) => {
      if (userId === null) {
        scope = null;
        return;
      }
      const nextPath = resolveScopedSettingsPath({
        userDataDir: params.userDataDir,
        userId,
        fileName: ACTION_READ_STATE_FILE_NAME,
      });
      scope = { subjectId: userId, path: nextPath, ...readStateFile(nextPath) };
    },
    snapshotCompletionUnread: () => {
      const snapshotScope = scope;
      return (actionId, completionEventId) => {
        if (snapshotScope === null || completionEventId === null) return false;
        return !snapshotScope.entries.some(
          (entry) => entry.action_id === actionId && entry.completion_event_id === completionEventId
        );
      };
    },
    markCompletionViewed: ({ subjectId, actionId, completionEventId }) => {
      const target = subjectScope(subjectId);
      save(target, {
        entries: withViewed(target.entries, [{ actionId, completionEventId }]),
        todoBaseline: target.todoBaseline,
      });
    },
    todoBaselinePending: (subjectId) =>
      scope !== null && scope.subjectId === subjectId && !scope.todoBaseline,
    recordTodoBaseline: (subjectId, completions) => {
      const target = subjectScope(subjectId);
      // Of two first reads that race, the first records: one only the later read saw is newer.
      if (target.todoBaseline) return;
      save(target, { entries: withViewed(target.entries, completions), todoBaseline: true });
    },
  };
}
