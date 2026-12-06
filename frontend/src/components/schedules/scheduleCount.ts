/** How many schedules go with a conversation, or `unknown` when the list could not be read. */
export type ConversationScheduleCount = number | 'unknown';

/**
 * Counts the schedules that go when the conversation, or the TODO, is deleted: those asked for in
 * the conversation or sending to it, and the TODO's own. A TODO's schedules go only with the TODO.
 */
export async function countConversationSchedules({
  actionId,
  todoId,
}: {
  actionId: string | null;
  todoId: string | null;
}): Promise<ConversationScheduleCount> {
  try {
    const hooks = window.electron?.hooks;
    if (!hooks) throw new Error('Schedules bridge is unavailable.');
    const list = await hooks.list();
    return list.hooks.filter((hook) =>
      hook.todo_id === null
        ? actionId !== null &&
          (hook.created_from_action_id === actionId || hook.target_action_id === actionId)
        : hook.todo_id === todoId
    ).length;
  } catch {
    return 'unknown';
  }
}
