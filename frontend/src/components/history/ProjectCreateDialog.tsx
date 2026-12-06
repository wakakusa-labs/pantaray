import { useEffect, useId, useRef, useState, type FormEvent } from 'react';

import { GoalFields } from '@/components/todo/progress/GoalFields';
import { useGoalDraft } from '@/components/todo/progress/useGoalDraft';
import { useI18n } from '@/context/useI18n';
import { displayNameFromPath } from '@/pages/settings/components/workspaceSettingsModel';
import type { useWorkspaceSettingsController } from '@/pages/settings/useWorkspaceSettingsController';
import { TODO_UX_ENABLED } from '@/todos/todoUxFeature';
import { useTodoProgressMutations } from '@/todos/useTodoProgressMutations';

import { ProjectFolders } from './ProjectFolders';

/** What did not go through once the project existed. */
type Unfinished = { name: string; folderPaths: string[]; goal: boolean };

const NEW_PROJECT_ID = 'new';
const noFolderPending = () => false;

/**
 * Creates a project: its name, the folders it works in, and a goal, the last two optional. The
 * project is made first, then its folders, then its goal. Once the project exists it stays: what
 * could not be set is told here, to be set again from the project's menu. Mounted only while
 * open, in the organization given (null for none); focus returns to where it opened from.
 */
export function ProjectCreateDialog({
  workspace,
  organizationId,
  onClose,
}: {
  workspace: Pick<
    ReturnType<typeof useWorkspaceSettingsController>,
    'createProject' | 'selectFolder' | 'errorMessage'
  >;
  organizationId: string | null;
  onClose: () => void;
}) {
  const { t } = useI18n();
  const dialogRef = useRef<HTMLDialogElement>(null);
  const nameRef = useRef<HTMLInputElement>(null);
  const closeRef = useRef<HTMLButtonElement>(null);
  const titleId = useId();
  const nameId = useId();
  const nameErrorId = useId();
  const [opener] = useState(() => document.activeElement);
  const [name, setName] = useState('');
  const [nameMissing, setNameMissing] = useState(false);
  const [folderPaths, setFolderPaths] = useState<string[]>([]);
  const goalDraft = useGoalDraft(null);
  const goalMutations = useTodoProgressMutations({});
  const [busy, setBusy] = useState(false);
  // The workspace's reason is this dialog's once it has tried something.
  const [tried, setTried] = useState(false);
  const [unfinished, setUnfinished] = useState<Unfinished | null>(null);

  useEffect(() => {
    const dialog = dialogRef.current;
    if (dialog && !dialog.open) dialog.showModal();
    nameRef.current?.focus();
    return () => {
      if (opener instanceof HTMLElement && opener.isConnected) opener.focus();
    };
  }, [opener]);
  useEffect(() => {
    if (unfinished) closeRef.current?.focus();
  }, [unfinished]);

  // What is under way finishes first: a project half made cannot be walked away from unseen.
  const close = () => {
    if (!busy) onClose();
  };

  const addFolder = async () => {
    setTried(true);
    const realPath = await workspace.selectFolder();
    if (realPath)
      setFolderPaths((paths) => (paths.includes(realPath) ? paths : [...paths, realPath]));
  };

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (busy) return;
    const trimmed = name.trim();
    const goal = goalDraft.blank ? null : goalDraft.read();
    const goalInvalid = !goalDraft.blank && goal === null;
    setNameMissing(trimmed === '');
    if (trimmed === '') nameRef.current?.focus();
    if (trimmed === '' || goalInvalid) return;
    setBusy(true);
    setTried(true);
    const created = await workspace.createProject(trimmed, organizationId, folderPaths);
    if (!created) {
      setBusy(false);
      // The disabled button held the focus; the name is what to fix.
      nameRef.current?.focus();
      return;
    }
    const goalSet =
      goal === null || (await goalMutations.setGoal(created.project.project_id, goal));
    if (created.unaddedFolderPaths.length === 0 && goalSet) {
      onClose();
      return;
    }
    setBusy(false);
    setUnfinished({ name: trimmed, folderPaths: created.unaddedFolderPaths, goal: !goalSet });
  };

  const reason = tried ? workspace.errorMessage : null;

  return (
    <dialog
      ref={dialogRef}
      className="history-delete-dialog project-folders-dialog project-create-dialog"
      aria-labelledby={titleId}
      onCancel={(event) => {
        event.preventDefault();
        close();
      }}
    >
      {unfinished ? (
        <>
          <h2 id={titleId}>{t('history.projects.create.created', { name: unfinished.name })}</h2>
          <div role="alert">
            {unfinished.folderPaths.length > 0 ? (
              <>
                <p>{t('history.projects.create.foldersFailed')}</p>
                <ul className="project-create-dialog__failed">
                  {unfinished.folderPaths.map((path) => (
                    <li key={path}>{path}</li>
                  ))}
                </ul>
              </>
            ) : null}
            {unfinished.goal ? (
              <p>
                {t('history.projects.create.goalFailed', {
                  reason: goalMutations.failure?.message ?? '',
                })}
              </p>
            ) : null}
          </div>
          <p>{t('history.projects.create.retry')}</p>
          <div className="history-delete-dialog__actions">
            <button
              type="button"
              ref={closeRef}
              className="history-filter-button"
              onClick={onClose}
            >
              {t('common.close')}
            </button>
          </div>
        </>
      ) : (
        <form noValidate onSubmit={(event) => void submit(event)}>
          <h2 id={titleId}>{t('history.projects.create.title')}</h2>
          <div className="todo-goal-form__field">
            <label htmlFor={nameId}>{t('history.projects.nameLabel')}</label>
            <input
              ref={nameRef}
              id={nameId}
              type="text"
              className="history-filter-input"
              value={name}
              aria-invalid={nameMissing ? true : undefined}
              aria-describedby={nameMissing ? nameErrorId : undefined}
              onChange={(event) => {
                setName(event.target.value);
                setNameMissing(false);
                setTried(false);
              }}
            />
            {nameMissing ? (
              <span id={nameErrorId} className="todo-goal-form__error">
                {t('history.projects.create.nameRequired')}
              </span>
            ) : null}
          </div>
          <fieldset className="project-create-dialog__group" disabled={busy}>
            <legend>{t('history.projects.create.folders')}</legend>
            <ProjectFolders
              projectId={NEW_PROJECT_ID}
              folders={folderPaths.map((path) => ({
                folder_id: path,
                display_name: displayNameFromPath(path),
                real_path: path,
              }))}
              isFolderPending={noFolderPending}
              onRemoveFolder={async (path) => {
                setFolderPaths((paths) => paths.filter((candidate) => candidate !== path));
                return true;
              }}
              onAddFolder={() => void addFolder()}
              emptyText={t('history.projects.create.foldersEmpty')}
              t={t}
            />
          </fieldset>
          {TODO_UX_ENABLED ? (
            <fieldset className="project-create-dialog__group" disabled={busy}>
              <legend>{t('history.projects.create.goal')}</legend>
              <GoalFields
                draft={goalDraft.draft}
                errors={goalDraft.errors}
                fieldRefs={goalDraft.fieldRefs}
                onChange={goalDraft.change}
              />
            </fieldset>
          ) : null}
          {reason ? (
            <p className="todo-goal-form__failure" role="alert">
              {reason}
            </p>
          ) : null}
          <div className="history-delete-dialog__actions">
            <button type="button" className="history-filter-button" disabled={busy} onClick={close}>
              {t('common.cancel')}
            </button>
            <button
              type="submit"
              className="history-filter-button"
              aria-busy={busy}
              disabled={busy}
            >
              {t('history.projects.create.submit')}
            </button>
          </div>
        </form>
      )}
    </dialog>
  );
}
