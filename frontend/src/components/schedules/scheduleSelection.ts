import type { HookView } from '../../../electron/src/settings/hooksFetch';

/** Which of the owner's schedules a list shows. */
export type ScheduleSelection = (hook: HookView) => boolean;

/** A conversation's schedules: those that continue it, and those asked for in it. */
export const conversationSchedules =
  (actionId: string): ScheduleSelection =>
  (hook) =>
    (hook.target_action_id ?? hook.created_from_action_id) === actionId;

/** A TODO's own schedules, set up with its suggestion. */
export const todoSchedules =
  (todoId: string): ScheduleSelection =>
  (hook) =>
    hook.todo_id === todoId;
