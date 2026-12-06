import { useId } from 'react';

import { useI18n } from '@/context/useI18n';
import type { MessageKey } from '@/i18n/types';

import {
  GOAL_TEXT_MAX_LENGTH,
  GOAL_UNIT_MAX_LENGTH,
  type GoalDraft,
  type GoalField,
  type GoalFieldErrors,
  type GoalFieldRefs,
} from './useGoalDraft';

import './progress.css';

/** The goal's words, amount with its unit, and deadline; `useGoalDraft` holds what they say. */
export function GoalFields({
  draft,
  errors,
  fieldRefs,
  onChange,
}: {
  draft: GoalDraft;
  errors: GoalFieldErrors;
  fieldRefs: GoalFieldRefs;
  onChange: (field: GoalField, value: string) => void;
}) {
  const { t } = useI18n();
  const idPrefix = useId();

  const field = (
    name: GoalField,
    label: MessageKey,
    input: { type: 'text' | 'number' | 'date'; maxLength?: number; placeholder?: MessageKey }
  ) => {
    const id = `${idPrefix}-${name}`;
    const error = errors[name];
    return (
      <div className="todo-goal-form__field">
        <label htmlFor={id}>{t(label)}</label>
        <input
          ref={(element) => {
            fieldRefs.current[name] = element;
          }}
          id={id}
          type={input.type}
          className="history-filter-input"
          value={draft[name]}
          maxLength={input.maxLength}
          placeholder={input.placeholder ? t(input.placeholder) : undefined}
          {...(input.type === 'number' ? { min: 0, step: 'any', inputMode: 'decimal' } : {})}
          aria-invalid={error ? true : undefined}
          aria-describedby={error ? `${id}-error` : undefined}
          onChange={(event) => onChange(name, event.target.value)}
        />
        {error ? (
          <span id={`${id}-error`} className="todo-goal-form__error">
            {t(error)}
          </span>
        ) : null}
      </div>
    );
  };

  return (
    <>
      {field('text', 'todoProgress.form.text', {
        type: 'text',
        maxLength: GOAL_TEXT_MAX_LENGTH,
        placeholder: 'todoProgress.form.textHint',
      })}
      <div className="todo-goal-form__pair">
        {field('target', 'todoProgress.form.target', { type: 'number' })}
        {field('unit', 'todoProgress.form.unit', {
          type: 'text',
          maxLength: GOAL_UNIT_MAX_LENGTH,
          placeholder: 'todoProgress.form.unitHint',
        })}
      </div>
      {field('deadline', 'todoProgress.form.deadline', { type: 'date' })}
    </>
  );
}
