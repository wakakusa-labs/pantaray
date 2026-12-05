import { QuickTodoPicker } from '@/components/agent-overlay/QuickTodoPicker';
import { useI18n } from '@/context/useI18n';
import type { TodoPlace, TodoPlaceName } from '@/todos/groupTodosByProject';

import { placeChoiceId, type TodoPlaceChoice } from './todoPlaceChoices';

/**
 * Where a TODO sits, as one quiet line: 「組織 › プロジェクト」, the project alone in no
 * organization, and the list's 「その他」 for no project. The Overlay and the main window's
 * conversation headers both show it, each placing it with `className`.
 */
export function TodoPlace({ place, className }: { place: TodoPlaceName; className?: string }) {
  const { t } = useI18n();
  const project = place.project ?? t('todo.noProject');
  return (
    <p className={className}>
      {place.organization === null
        ? project
        : t('todo.place', { organization: place.organization, project })}
    </p>
  );
}

/**
 * A TODO's place as the chip a list of every place shows after its text, which opens the places
 * to put it in. A TODO in no place shows ＋ プロジェクト on the row's hover and focus.
 */
export function TodoPlaceChip({
  choices,
  place,
  text,
  pending,
  onChange,
}: {
  choices: readonly TodoPlaceChoice[];
  place: TodoPlace;
  /** The TODO's text, or the new line's name, which names the button with the place. */
  text: string;
  /**
   * A write on the TODO is waiting: a place chosen now would race it, so it is dropped. The chip
   * stays enabled, so the focus a choice hands back to it is not lost while the write answers.
   */
  pending?: boolean;
  onChange: (place: TodoPlace) => void;
}) {
  const { t } = useI18n();
  const selected = placeChoiceId(place);
  const empty = selected === null;
  const name = choices.find((choice) => choice.id === selected)?.name ?? t('todo.noProject');
  return (
    <QuickTodoPicker
      label={t('todo.placeMenu')}
      triggerLabel={
        empty ? t('todo.row.noPlace', { text }) : t('todo.row.place', { place: name, text })
      }
      triggerClassName={empty ? 'todo-row__chip todo-row__chip--empty' : 'todo-row__chip'}
      mark={null}
      value={name}
      choices={choices}
      selected={selected}
      onSelect={(id) => {
        const choice = choices.find((candidate) => candidate.id === id);
        if (choice && id !== selected && !pending) onChange(choice.place);
      }}
    >
      {empty ? t('todo.placeEmpty') : name}
    </QuickTodoPicker>
  );
}
