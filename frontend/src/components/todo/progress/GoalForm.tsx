import { useEffect, useId, useRef, useState, type FormEvent } from 'react';

import { useI18n } from '@/context/useI18n';

import type { GoalView } from '../../../../electron/src/todos/todoContracts';
import type { GoalInput } from '../../../todos/useTodoProgressMutations';
import { GoalFields } from './GoalFields';
import { useGoalDraft } from './useGoalDraft';

import './progress.css';

/**
 * Sets or edits a project's goal, or removes it. Mounted only while open; the caller moves
 * focus back once it is gone. A write the backend refused is told in `failure`.
 */
export function GoalForm({
  projectName,
  goal,
  failure,
  onSave,
  onClear,
  onClose,
}: {
  projectName: string;
  /** The goal being edited; null to set a new one. */
  goal: GoalView | null;
  failure: string | null;
  /** Resolves true once the goal was saved and read again. */
  onSave: (goal: GoalInput) => Promise<boolean>;
  onClear: () => Promise<boolean>;
  onClose: () => void;
}) {
  const { t } = useI18n();
  const dialogRef = useRef<HTMLDialogElement>(null);
  const titleId = useId();
  const goalDraft = useGoalDraft(goal);
  const [busy, setBusy] = useState(false);
  // A form closed while its write was pending is gone: the write's answer must not close the
  // form opened after it, which the same `onClose` would.
  const openRef = useRef(false);
  useEffect(() => {
    openRef.current = true;
    const dialog = dialogRef.current;
    if (dialog && !dialog.open) dialog.showModal();
    return () => {
      openRef.current = false;
    };
  }, []);

  const run = async (write: () => Promise<boolean>) => {
    setBusy(true);
    const done = await write();
    if (!openRef.current) return;
    setBusy(false);
    if (done) onClose();
  };

  const submit = (event: FormEvent) => {
    event.preventDefault();
    const input = goalDraft.read();
    if (input) void run(() => onSave(input));
  };

  return (
    <dialog
      ref={dialogRef}
      className="todo-goal-form"
      aria-labelledby={titleId}
      onCancel={(event) => {
        event.preventDefault();
        onClose();
      }}
    >
      <form noValidate onSubmit={submit}>
        <h2 id={titleId}>
          {t(goal ? 'todoProgress.form.titleEdit' : 'todoProgress.form.titleSet', {
            project: projectName,
          })}
        </h2>
        <GoalFields
          draft={goalDraft.draft}
          errors={goalDraft.errors}
          fieldRefs={goalDraft.fieldRefs}
          onChange={goalDraft.change}
        />
        {failure ? (
          <p className="todo-goal-form__failure" role="alert">
            {failure}
          </p>
        ) : null}
        <div className="todo-goal-form__actions">
          {goal ? (
            <button
              type="button"
              className="history-filter-button todo-goal-form__clear"
              disabled={busy}
              onClick={() => void run(onClear)}
            >
              {t('todoProgress.form.clear')}
            </button>
          ) : null}
          <button type="button" className="history-filter-button" onClick={onClose}>
            {t('common.cancel')}
          </button>
          <button type="submit" className="history-filter-button" disabled={busy}>
            {t('common.save')}
          </button>
        </div>
      </form>
    </dialog>
  );
}
