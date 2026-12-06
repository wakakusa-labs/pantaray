import type { ActionConversationView } from '../../../electron/src/actions/actionConversationModel';

/**
 * For each schedule a step saved, the key of the last step that saved it. A change to a schedule,
 * or a save that found it already there, names the same schedule again, and the conversation
 * shows it once, where it was last set: that is the state it is in now.
 */
export function lastScheduleSteps(
  items: ActionConversationView['items']
): ReadonlyMap<string, string> {
  const steps = new Map<string, string>();
  for (const item of items) {
    if (item.kind !== 'run') continue;
    for (const line of item.lines)
      if (line.kind === 'tool' && line.entry.hook_id) steps.set(line.entry.hook_id, line.key);
  }
  return steps;
}
