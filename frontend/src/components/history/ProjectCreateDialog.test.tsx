import { cleanup, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';

import { UiLanguageProvider } from '@/context/UiLanguageContext';
import type { WorkspaceProject } from '@/pages/settings/components/workspaceSettingsModel';

import { ProjectCreateDialog } from './ProjectCreateDialog';

const PROJECT: WorkspaceProject = {
  project_id: 'p-1',
  display_name: '新製品',
  sort_order: 0,
  organization_ids: [],
};

const createProject = vi.fn();
const selectFolder = vi.fn();
const setGoal = vi.fn();
const onClose = vi.fn();
let errorMessage: string | null = null;

function renderDialog() {
  render(
    <UiLanguageProvider initialLanguage="ja">
      <ProjectCreateDialog
        workspace={{ createProject, selectFolder, errorMessage }}
        organizationId="org-1"
        onClose={onClose}
      />
    </UiLanguageProvider>
  );
  return screen.getByRole('dialog', { name: 'プロジェクトを作成' });
}

const nameField = () => screen.getByRole('textbox', { name: 'プロジェクト名' });
const submit = () => userEvent.click(screen.getByRole('button', { name: '作成' }));

beforeEach(() => {
  errorMessage = null;
  createProject.mockReset();
  selectFolder.mockReset();
  setGoal.mockReset().mockResolvedValue({ kind: 'ok', result: {} });
  onClose.mockReset();
  window.electron = { todos: { setGoal } } as unknown as Window['electron'];
});

afterEach(cleanup);

it('asks for a name, and names what is half-filled in the goal, before anything is made', async () => {
  const dialog = renderDialog();
  expect(nameField()).toHaveFocus();
  expect(within(dialog).getByText('フォルダはまだありません。')).toBeInTheDocument();

  await submit();
  expect(within(dialog).getByText('プロジェクト名を入力してください。')).toBeInTheDocument();
  expect(nameField()).toHaveAttribute('aria-invalid', 'true');
  expect(nameField()).toHaveFocus();

  await userEvent.type(nameField(), '新製品');
  await userEvent.type(within(dialog).getByLabelText('単位'), '件');
  await submit();
  expect(within(dialog).getByText('量は 0 より大きい数で書いてください。')).toBeInTheDocument();
  expect(within(dialog).getByLabelText('量')).toHaveFocus();
  expect(createProject).not.toHaveBeenCalled();
});

it('makes the project, then its folders, then its goal, and closes once all of it is done', async () => {
  createProject.mockResolvedValue({ project: PROJECT, unaddedFolderPaths: [] });
  selectFolder
    .mockResolvedValueOnce('/Users/me/launch')
    .mockResolvedValueOnce('/Users/me/launch')
    .mockResolvedValueOnce('/Users/me/docs')
    .mockResolvedValueOnce(null);
  const dialog = renderDialog();
  await userEvent.type(nameField(), '  新製品 ');
  const addFolder = within(dialog).getByRole('button', { name: 'フォルダを追加' });
  for (let picks = 0; picks < 4; picks += 1) await userEvent.click(addFolder);
  // A folder picked twice is listed once, and one taken out is not sent.
  expect(within(dialog).getAllByRole('listitem')).toHaveLength(2);
  await userEvent.click(within(dialog).getByRole('button', { name: 'launch を外す' }));
  await userEvent.type(within(dialog).getByLabelText('量'), '10');
  await userEvent.type(within(dialog).getByLabelText('単位'), '件');
  await submit();

  await waitFor(() => expect(onClose).toHaveBeenCalledOnce());
  expect(createProject).toHaveBeenCalledWith('新製品', 'org-1', ['/Users/me/docs']);
  expect(setGoal).toHaveBeenCalledWith({
    project_id: 'p-1',
    text: null,
    target: { quantity: 10, unit: '件' },
    deadline: null,
  });
});

it('keeps the dialog for a name the workspace refused, with its reason', async () => {
  createProject.mockResolvedValue(null);
  errorMessage = '新製品 という名前のプロジェクトがすでにあります。';
  const dialog = renderDialog();
  expect(within(dialog).queryByRole('alert')).toBeNull();
  await userEvent.type(nameField(), '新製品');
  await submit();

  expect(await within(dialog).findByRole('alert')).toHaveTextContent(errorMessage);
  expect(setGoal).not.toHaveBeenCalled();
  expect(onClose).not.toHaveBeenCalled();
  expect(nameField()).toHaveFocus();
});

it('keeps the project and tells what could not be set once it exists', async () => {
  createProject.mockResolvedValue({
    project: PROJECT,
    unaddedFolderPaths: ['/Users/me/launch'],
  });
  setGoal.mockResolvedValue({ kind: 'refused', code: 'TODO_GOAL_DEADLINE_BEFORE_SET' });
  const dialog = renderDialog();
  await userEvent.type(nameField(), '新製品');
  await userEvent.type(within(dialog).getByLabelText('目標'), '発売する');
  await submit();

  const alert = await within(dialog).findByRole('alert');
  expect(within(dialog).getByRole('heading')).toHaveTextContent('新製品 を作成しました。');
  expect(alert).toHaveTextContent('次のフォルダを追加できませんでした。');
  expect(alert).toHaveTextContent('/Users/me/launch');
  expect(alert).toHaveTextContent('目標を設定できませんでした。');
  expect(alert).toHaveTextContent('期限は、目標を決めた日か、それより後の日にしてください。');
  expect(
    within(dialog).getByText('プロジェクトのメニューから設定し直せます。')
  ).toBeInTheDocument();
  // The project is not made again, and the form does not come back.
  expect(createProject).toHaveBeenCalledOnce();
  expect(within(dialog).queryByRole('textbox')).toBeNull();
  const close = within(dialog).getByRole('button', { name: '閉じる' });
  expect(close).toHaveFocus();
  await userEvent.click(close);
  expect(onClose).toHaveBeenCalledOnce();
});

it('cannot be closed while the project is being made', async () => {
  let finish: (value: unknown) => void = () => {};
  createProject.mockReturnValue(new Promise((resolve) => (finish = resolve)));
  const dialog = renderDialog();
  await userEvent.type(nameField(), '新製品');
  await submit();

  const cancel = within(dialog).getByRole('button', { name: 'キャンセル' });
  expect(cancel).toBeDisabled();
  dialog.dispatchEvent(new Event('cancel', { cancelable: true }));
  expect(onClose).not.toHaveBeenCalled();
  finish({ project: PROJECT, unaddedFolderPaths: [] });
  await waitFor(() => expect(onClose).toHaveBeenCalledOnce());
});
