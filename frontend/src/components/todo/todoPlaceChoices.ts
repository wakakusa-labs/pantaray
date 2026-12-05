import type { MessageKey } from '@/i18n/types';
import type { WorkspaceSettings } from '@/pages/settings/components/workspaceSettingsModel';
import { todoProjectSlots, type TodoPlace } from '@/todos/groupTodosByProject';

type Translate = (key: MessageKey, vars?: Record<string, string | number>) => string;

/** A place a TODO can be put in, by the id the place menu picks it with and its name. */
export type TodoPlaceChoice = { id: string | null; name: string; place: TodoPlace };

/** A place's id in the menu: null is no place at all, the list's その他. */
export const placeChoiceId = ({ projectId, organizationId }: TodoPlace): string | null =>
  projectId !== null
    ? `project:${projectId}`
    : organizationId !== null
      ? `organization:${organizationId}`
      : null;

/**
 * Every place a TODO can be put in, in the list's order: each organization's projects and the
 * organization itself, the projects in no organization, then none. A project in several
 * organizations is named once, under the first, as the list names it.
 */
export function todoPlaceChoices(
  settings: Pick<WorkspaceSettings, 'organizations' | 'projects'>,
  t: Translate
): TodoPlaceChoice[] {
  return todoProjectSlots(settings, { scope: 'all' }, { project: 'any' }).map((slot) => {
    const place = { projectId: slot.projectId, organizationId: slot.organizationId };
    const organization = slot.organization?.kind === 'organization' ? slot.organization.name : null;
    const name =
      organization !== null && slot.projectName !== null
        ? t('todo.place', { organization, project: slot.projectName })
        : (organization ?? slot.projectName ?? t('todo.noProject'));
    return { id: placeChoiceId(place), name, place };
  });
}
