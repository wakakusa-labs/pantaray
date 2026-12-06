import { Repeat, Trash2 } from 'lucide-react';

import { useI18n } from '@/context/useI18n';
import type { MessageKey } from '@/i18n/types';
import type { TodoPlace } from '@/todos/groupTodosByProject';
import type { TodoDatesChange } from '@/todos/useTodoMutations';

import type { TodoView } from '../../../electron/src/todos/todoContracts';
import { TodoDateRangePicker } from './TodoDateRangePicker';
import { TodoPlaceChip } from './TodoPlace';
import type { TodoPlaceChoice } from './todoPlaceChoices';
import { dueDay, type TodoDates } from './todoDates';

import './todo.css';

/** How a state word is drawn: Pantaray's question in weight, its work in grey, done faint. */
type StateTone = 'ask' | 'working' | 'quiet' | 'done';

/**
 * Where the TODO stands, in a word; the conversation beside the list tells the rest. `startsOn`
 * names the day a TODO scheduled for later starts. Null: there is nothing to say, as for a TODO
 * handed over to the user, one waiting for the user's reply or one whose run failed: the
 * conversation shows those.
 */
function stateWord(todo: TodoView): { key: MessageKey; tone: StateTone; startsOn?: string } | null {
  // Pantaray's request to delete waits for the user, whatever the work's own state.
  if (todo.deletion_request) return { key: 'todo.state.deletionRequested', tone: 'ask' };
  const { state } = todo;
  switch (state.kind) {
    case 'done':
      return { key: 'todo.state.done', tone: 'done' };
    case 'working':
      return { key: 'todo.state.working', tone: 'working' };
    case 'partial':
      return { key: 'todo.state.partial', tone: 'quiet' };
    case 'waiting':
    case 'handed_over':
      return null;
    case 'stopped':
      // A failed run has no word of its own: the conversation beside the list says what happened.
      return state.outcome === 'failed' ? null : { key: 'todo.state.canceled', tone: 'quiet' };
    case 'not_started':
      if (state.reason === 'starting') return { key: 'todo.state.starting', tone: 'quiet' };
      return todo.starts_on === null
        ? { key: 'todo.state.unscheduled', tone: 'quiet' }
        : { key: 'todo.state.startsOn', tone: 'quiet', startsOn: todo.starts_on };
  }
}

/**
 * One TODO on one line: its check, a button that opens its conversation (its text, repeat mark and
 * unread dot), in a list of every place the chip of its place, its state in a word,
 * its due day, then its delete button. The due day, and the state of a TODO not started yet, open
 * its start and due day on one calendar. A start moved past today on
 * work Pantaray started stops that work until the day comes, when it continues in the same
 * conversation. A checked TODO stays in its place, struck through, and only its due day changes.
 * The rows go in a list.
 */
export function TodoRow({
  todo,
  placeChoices,
  today,
  selected,
  unread,
  pending,
  onToggleCheck,
  onSelect,
  onDelete,
  onSetDates,
  onSetPlace,
}: {
  todo: TodoView;
  /** In one list of every place, the places the chip after the text moves it to; absent in a group. */
  placeChoices?: readonly TodoPlaceChoice[];
  /** The backend's today, which decides whether the due day has passed. */
  today: string;
  selected: boolean;
  /**
   * Its conversation has a final output, or Pantaray's comment, the user has not seen; a done row
   * shows it too.
   */
  unread: boolean;
  /** A write on this row is waiting for its answer; its controls wait with it. */
  pending: boolean;
  onToggleCheck: () => void;
  onSelect: () => void;
  onDelete: () => void;
  onSetDates: (change: TodoDatesChange) => void;
  onSetPlace: (place: TodoPlace) => void;
}) {
  const { t, language } = useI18n();
  const done = todo.state.kind === 'done';
  const state = stateWord(todo);
  const stateText =
    state === null
      ? ''
      : state.startsOn === undefined
        ? t(state.key)
        : t(state.key, { date: dueDay(language, state.startsOn) });
  const notStarted = todo.deletion_request === null && todo.state.kind === 'not_started';
  // A done TODO's work is over, and a Suggestion's starts only from the user's answer to it.
  const startFixed = done || todo.conversation.kind === 'suggestion';
  // Without a word the cell stays, empty, so the due days line up.
  const stateClass =
    state === null ? 'todo-row__state' : `todo-row__state todo-row__state--${state.tone}`;
  const late = !done && todo.due !== null && todo.due.date < today;
  const dueText = todo.due ? dueDay(language, todo.due.date) : t('todo.add.noDue');
  const dates = { start: todo.starts_on, due: todo.due?.date ?? null };
  // Only what changed is written; a new due day keeps the TODO's repeat.
  const setDates = (next: TodoDates) => {
    const due = next.due === null ? null : { date: next.due, repeat: todo.due?.repeat ?? 'none' };
    if (next.start === dates.start) onSetDates({ due });
    else if (next.due === dates.due) onSetDates({ startsOn: next.start });
    else onSetDates({ startsOn: next.start, due });
  };
  return (
    <li
      className={done ? 'todo-row todo-row--done' : late ? 'todo-row todo-row--late' : 'todo-row'}
    >
      {/* Named with the TODO's text alone: the box's state says whether it is done, and a name that
          read as a status would be taken for one in a screen record. The backend's answer checks it. */}
      <input
        type="checkbox"
        className="todo-check"
        aria-label={todo.text}
        checked={done}
        disabled={pending}
        onChange={onToggleCheck}
      />
      {/* The chip is a button of its own beside the body, so the blank after them still opens the
          conversation for the pointer; the keyboard has the body. */}
      <div
        className="todo-row__main"
        onClick={(event) => {
          if (event.target === event.currentTarget) onSelect();
        }}
      >
        <button
          type="button"
          className="todo-row__body"
          aria-current={selected ? 'true' : undefined}
          onClick={onSelect}
        >
          <span className="todo-row__title">
            <span className="todo-row__text">{todo.text}</span>
            {todo.due?.repeat === 'weekly' ? (
              <Repeat
                className="todo-row__repeat"
                size={13}
                role="img"
                aria-label={t('todo.due.weekly')}
              />
            ) : null}
            {unread ? (
              <span className="todo-row__unread" role="img" aria-label={t('todo.row.unread')} />
            ) : null}
          </span>
        </button>
        {placeChoices ? (
          <TodoPlaceChip
            choices={placeChoices}
            place={{ projectId: todo.project_id, organizationId: todo.organization_id }}
            text={todo.text}
            pending={pending}
            onChange={onSetPlace}
          />
        ) : null}
      </div>
      {/* Until Pantaray starts, the state word names the start, so it opens the calendar too. */}
      {notStarted ? (
        <TodoDateRangePicker
          triggerLabel={
            todo.starts_on === null
              ? t('todo.row.noStart', { text: todo.text })
              : t('todo.row.start', { state: stateText, text: todo.text })
          }
          triggerClassName={`todo-row__date ${stateClass}`}
          dates={dates}
          today={today}
          opensOn="start"
          disabled={pending}
          onChange={setDates}
        >
          {stateText}
        </TodoDateRangePicker>
      ) : (
        <span className={stateClass}>{stateText}</span>
      )}
      <TodoDateRangePicker
        triggerLabel={
          todo.due
            ? t('todo.row.due', { date: dueText, text: todo.text })
            : t('todo.row.noDue', { text: todo.text })
        }
        triggerClassName={
          todo.due === null
            ? 'todo-row__date todo-row__due todo-row__due--none'
            : late
              ? 'todo-row__date todo-row__due todo-row__due--late'
              : 'todo-row__date todo-row__due'
        }
        dates={dates}
        today={today}
        opensOn="due"
        startFixed={startFixed}
        disabled={pending}
        onChange={setDates}
      >
        {dueText}
      </TodoDateRangePicker>
      <button
        type="button"
        className="todo-row__delete"
        aria-label={t('todo.deleteNamed', { text: todo.text })}
        data-tooltip={t('todo.delete')}
        disabled={pending}
        onClick={onDelete}
      >
        <Trash2 size={14} aria-hidden="true" />
      </button>
    </li>
  );
}
