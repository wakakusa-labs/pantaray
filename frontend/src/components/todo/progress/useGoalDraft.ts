import { useRef, useState } from 'react';

import type { MessageKey } from '@/i18n/types';

import type { GoalView } from '../../../../electron/src/todos/todoContracts';
import type { GoalInput } from '../../../todos/useTodoProgressMutations';

/** `GOAL_TEXT_MAX_LENGTH`, `GOAL_UNIT_MAX_LENGTH` (`schema/todo_progress.py`), in UTF-16 units. */
export const GOAL_TEXT_MAX_LENGTH = 200;
export const GOAL_UNIT_MAX_LENGTH = 20;

export type GoalField = 'text' | 'target' | 'unit' | 'deadline';
export type GoalDraft = Readonly<Record<GoalField, string>>;
export type GoalFieldErrors = Partial<Record<GoalField, MessageKey>>;
export type GoalFieldRefs = { current: Partial<Record<GoalField, HTMLInputElement | null>> };

const FIELDS: readonly GoalField[] = ['text', 'target', 'unit', 'deadline'];

/**
 * The goal the draft names, or what to fix in it: words, an amount with its unit, or both, and an
 * optional deadline. Whether the deadline is too early is the backend's.
 */
function readGoalDraft(
  draft: GoalDraft
): { kind: 'ok'; goal: GoalInput } | { kind: 'invalid'; errors: GoalFieldErrors } {
  const text = draft.text.trim();
  const amount = draft.target.trim();
  const unit = draft.unit.trim();
  const quantity = Number(amount);
  const hasTarget = amount !== '' || unit !== '';
  const errors: GoalFieldErrors = {
    ...(text || hasTarget ? {} : { text: 'todoProgress.form.error.textOrTarget' }),
    ...(!hasTarget || (Number.isFinite(quantity) && quantity > 0)
      ? {}
      : { target: 'todoProgress.form.error.target' }),
    ...(!hasTarget || unit ? {} : { unit: 'todoProgress.form.error.unit' }),
  };
  if (Object.keys(errors).length > 0) return { kind: 'invalid', errors };
  return {
    kind: 'ok',
    goal: {
      text: text || null,
      target: hasTarget ? { quantity, unit } : null,
      deadline: draft.deadline || null,
    },
  };
}

const draftOf = (goal: GoalView | null): GoalDraft => ({
  text: goal?.text ?? '',
  target: goal?.target ? String(goal.target.quantity) : '',
  unit: goal?.target?.unit ?? '',
  deadline: goal?.deadline ?? '',
});

/**
 * The goal fields' draft, shared by every form that sets a goal (`GoalFields` draws them): what
 * was typed, what is left to fix once a read has said so, and the inputs to focus first.
 */
export function useGoalDraft(goal: GoalView | null) {
  const [draft, setDraft] = useState<GoalDraft>(() => draftOf(goal));
  const [errors, setErrors] = useState<GoalFieldErrors>({});
  const fieldRefs: GoalFieldRefs = useRef({});

  return {
    draft,
    errors,
    fieldRefs,
    /** Nothing typed in any field. */
    blank: FIELDS.every((field) => draft[field].trim() === ''),
    change: (field: GoalField, value: string) => {
      const next = { ...draft, [field]: value };
      setDraft(next);
      // Once a read has said what to fix, each edit shows only what is still left to fix.
      if (Object.keys(errors).length > 0) {
        const read = readGoalDraft(next);
        setErrors(read.kind === 'invalid' ? read.errors : {});
      }
    },
    /** The goal the draft names; null once what to fix is shown and its first field has focus. */
    read: (): GoalInput | null => {
      const read = readGoalDraft(draft);
      if (read.kind === 'ok') {
        setErrors({});
        return read.goal;
      }
      setErrors(read.errors);
      const first = FIELDS.find((field) => read.errors[field]);
      if (first) fieldRefs.current[first]?.focus();
      return null;
    },
  };
}
