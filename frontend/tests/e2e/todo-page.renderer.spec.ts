import { test, expect, type Locator, type Page, type TestInfo } from '@playwright/test';
import type { ViteDevServer } from 'vite';
import type { OverlaySnapshot } from '../../src/components/agent-overlay/model/overlayTypes';
import type {
  DeletedTodoView,
  GoalProgress,
  GoalView,
  ProgressPeriodView,
  ProgressRecordView,
  TodoGoalRequest,
  TodoProgressPage,
  TodoProgressQuery,
  TodoProjectRefRequest,
  TodoScopeQuery,
  TodoCreateRequest,
  TodoDueRequest,
  TodoPlaceRequest,
  TodoStartRequest,
  TodoListResult,
  TodoListQuery,
  TodoView,
} from '../../electron/src/todos/todoContracts';
import type {
  TodoImportRefRequest,
  TodoImportRegisterRequest,
  TodoImportResult,
  TodoImportStartRequest,
  TodoImportView,
  TodoImportWriteRequest,
} from '../../electron/src/todos/todoImportContracts';
import type { ActionConversationPage } from '../../electron/src/actions/actionContracts';
import type { ActionLiveUpdate } from '../../electron/src/actions/actionLiveCore';
import type { AcceptActionRequest } from '../../electron/src/orchestration/eventContracts';
import { waitForAnimationsToSettle } from './animations';
import { startRendererServer } from './rendererServer';
import { saveScreenshot, screenshotsRequested } from './screenshots';
import { installTaskDrafts } from './taskDrafts';

// The main window's home page (the TODO list) from the production entry, with deterministic IPC
// inputs: no Electron, no backend.
let vite: ViteDevServer;
let baseUrl: string;
test.beforeAll(async () => {
  vite = await startRendererServer();
  baseUrl = vite.resolvedUrls!.local[0];
});
test.afterAll(async () => vite.close());
test.use({ viewport: { width: 1360, height: 900 }, deviceScaleFactor: 2 });

const ORGANIZATIONS = [
  { organization_id: 'xer', display_name: 'Xer' },
  { organization_id: 'wakakusa', display_name: 'Wakakusa' },
];
const PROJECTS = [
  { project_id: 'estimate', display_name: '見積もり', sort_order: 0, organization_ids: ['xer'] },
  { project_id: 'hiring', display_name: '採用', sort_order: 1, organization_ids: ['xer'] },
  {
    project_id: 'product',
    display_name: 'プロダクト',
    sort_order: 2,
    organization_ids: ['wakakusa'],
  },
  { project_id: 'home', display_name: '家のこと', sort_order: 3, organization_ids: [] },
];

function todo(todoId: string, projectId: string | null, text: string, extra: Partial<TodoView>) {
  return {
    todo_id: todoId,
    project_id: projectId,
    organization_id: null,
    text,
    author: 'user',
    origin: { kind: 'written' },
    starts_on: '2026-11-02',
    due: null,
    state: { kind: 'working', note: null },
    deletion_request: null,
    auto_completion: null,
    appended: [],
    conversation: { kind: 'none' },
    ...extra,
  } satisfies TodoView;
}

const ITEMS: TodoView[] = [
  todo('t-resubmit', 'estimate', '見積書を再提出する', {
    author: 'ai',
    origin: { kind: 'suggestion' },
    starts_on: '2026-10-26',
    due: { date: '2026-11-06', repeat: 'none' },
    state: { kind: 'partial', note: '数量と納期は直しました' },
    conversation: {
      kind: 'action',
      action_id: 'action-resubmit',
      latest_completion_event_id: null,
    },
  }),
  todo('t-cards', 'estimate', '名刺 40 枚を入れておく', {
    state: { kind: 'done', by: 'user', at: '2026-11-03T02:00:00.000Z' },
  }),
  todo('t-questions', 'hiring', '来週の面接の質問リストを作る', {
    author: 'ai',
    origin: { kind: 'suggestion' },
    state: { kind: 'waiting', reason: 'approval', note: null },
    conversation: { kind: 'suggestion', suggestion_id: 'suggestion-questions' },
  }),
  // Added before the TODO due 11/5 beside it, so 期限順 puts it second.
  todo('t-branches', 'product', '古いブランチを消す', {
    state: { kind: 'partial', note: null },
    deletion_request: {
      request_id: 'request-branches',
      reason: 'どれも main に取り込み済みで、残す理由が見当たりません。',
    },
    conversation: {
      kind: 'action',
      action_id: 'action-branches',
      latest_completion_event_id: null,
    },
  }),
  todo('t-notes', 'product', 'リリースノートの下書きを書く', {
    due: { date: '2026-11-05', repeat: 'none' },
    state: { kind: 'working', note: '変更点を集めています' },
    conversation: { kind: 'action', action_id: 'action-notes', latest_completion_event_id: null },
  }),
  todo('t-garbage', 'home', '粗大ごみの申し込み', {
    due: { date: '2026-11-07', repeat: 'weekly' },
    origin: { kind: 'recurrence' },
    state: { kind: 'waiting', reason: 'reply', note: '回収日を選んでください' },
    conversation: { kind: 'action', action_id: 'action-garbage', latest_completion_event_id: null },
  }),
  todo('t-tax', null, 'ふるさと納税の上限を調べる', {
    author: 'ai',
    state: { kind: 'done', by: 'ai', at: '2026-11-04T01:00:00.000Z' },
    conversation: { kind: 'action', action_id: 'action-tax', latest_completion_event_id: null },
  }),
];

const DELETED: DeletedTodoView[] = [
  {
    todo_id: 'd-old-estimate',
    project_id: 'estimate',
    text: '旧版の見積書を整理する',
    deleted_by: 'user',
    deleted_at: '2026-10-29T03:00:00.000Z',
    purge_on: '2026-11-28',
  },
  {
    todo_id: 'd-slack',
    project_id: null,
    text: 'Slack の通知設定を見直す',
    deleted_by: 'ai_approved_by_user',
    deleted_at: '2026-10-07T03:00:00.000Z',
    purge_on: '2026-11-05',
  },
];

/** 見積もり's goal; the other projects start without one. */
const GOALS: GoalView[] = [
  {
    project_id: 'estimate',
    text: '受注',
    target: { quantity: 10, unit: '件' },
    deadline: '2026-12-25',
    set_at: '2026-10-01T03:00:00.000Z',
  },
];

const progressRecord = (
  recordId: string,
  todoId: string,
  projectId: string | null,
  quantity: number,
  unit: string,
  note: string,
  recordedAt: string,
  evidence: ProgressRecordView['evidence']
): ProgressRecordView => ({
  record_id: recordId,
  todo_id: todoId,
  project_id: projectId,
  quantity,
  unit,
  note,
  evidence,
  recorded_at: recordedAt,
});

const RECORDS: ProgressRecordView[] = [
  progressRecord(
    'r-maruwa',
    't-resubmit',
    'estimate',
    1,
    '件',
    '丸和商事から受注',
    '2026-11-03T03:00:00.000Z',
    { kind: 'action_steps', action_id: 'action-resubmit', step_ids: ['step-1'] }
  ),
  progressRecord(
    'r-hokusei',
    't-cards',
    'estimate',
    2,
    '件',
    '北星と東和から受注',
    '2026-10-28T03:00:00.000Z',
    { kind: 'user' }
  ),
  progressRecord(
    'r-yamato',
    't-resubmit',
    'estimate',
    1,
    '件',
    '大和製作所から受注',
    '2026-10-14T03:00:00.000Z',
    { kind: 'action_steps', action_id: 'action-resubmit', step_ids: ['step-2'] }
  ),
  progressRecord(
    'r-notes',
    't-notes',
    'product',
    1,
    '本',
    '10 月分のリリースノートを公開',
    '2026-11-02T03:00:00.000Z',
    { kind: 'action_steps', action_id: 'action-notes', step_ids: ['step-3'] }
  ),
];

const SUGGESTION: OverlaySnapshot = {
  suggestionId: 'suggestion-questions',
  commandId: 'command-1',
  interactionContract: 'action_offer',
  suggestionText:
    '来週の面接に向けて、職務経歴書と募集要項から質問リストの下書きを作っておきましょうか。',
  reactionState: null,
  reactionTimestamp: null,
  actionPhase: 'idle',
  actionStatus: null,
  actionErrorCode: null,
  actionFailureStage: null,
  actionFailureMessagePublic: null,
  processId: null,
  actionId: null,
  updatedAt: '2026-11-04T00:00:00Z',
  lastSequence: 1,
  isLive: true,
};

/** A finished Action begun from a suggestion, with the reply that accepted it. */
function actionFromSuggestion(
  actionId: string,
  finalOutput = '10 月分の変更点を下書きにまとめました。'
): ActionLiveUpdate {
  const approved = {
    suggestion_id: 'suggestion-notes',
    content: '今週の変更点から、10 月分のリリースノートの下書きを作っておきましょうか。',
  };
  return {
    kind: 'action_updated',
    snapshot: {
      actionId,
      page: {
        action: {
          action_id: actionId,
          suggestion_id: approved.suggestion_id,
          approved_suggestion: approved,
          status: 'success',
          latest_run_id: 'run-1',
          resumable: false,
        },
        runs: [
          {
            run_id: 'run-1',
            status: 'success',
            started_at: '2026-11-04T00:00:00.000000Z',
            completed_at: '2026-11-04T00:01:00.000000Z',
            completion_event_id: 'completion-1',
            final_output: finalOutput,
            error: null,
            entries: [
              {
                step_kind: 'user',
                chat_note: null,
                approved_suggestion: approved,
                step_id: 'step-1',
                step_number: 1,
                content: '箇条書きで短めに',
                message_id: 'message-1',
                accepted_sequence: 1,
                images: [],
                project_refs: [],
                status: 'adopted',
              },
            ],
          },
        ],
        unadopted_messages: [],
        next_cursor: null,
      },
      pageVersion: 1,
      transientToolSteps: [],
      approvalBlockers: [],
      userBrowserWaits: [],
      appBrowserLive: false,
      lifecycle: null,
    },
  };
}

async function openHome(page: Page, search = '', suggestion: OverlaySnapshot = SUGGESTION) {
  await page.addInitScript(
    ({ organizations, projects, items, deleted, suggestion, initialGoals, records }) => {
      localStorage.setItem('pantaray_ui_language', 'ja');
      const noop = () => {};
      const shift = (date: string, days: number) =>
        new Date(Date.parse(`${date}T00:00:00Z`) + days * 86_400_000).toISOString().slice(0, 10);
      // The backend's scope: a TODO belongs to its project's organization, or to its own while it
      // has no project.
      const inScope = (
        projectId: string | null,
        query: TodoScopeQuery,
        organizationId: string | null = null
      ) => {
        if (query.scope === 'all') return true;
        const ids =
          projectId === null
            ? [organizationId].filter((id) => id !== null)
            : (projects.find((p) => p.project_id === projectId)?.organization_ids ?? []);
        return query.scope === 'no_organization'
          ? ids.length === 0
          : ids.includes(query.organization_id!);
      };
      const TODAY = '2026-11-04';
      const notStarted = (startsOn: string | null): TodoView['state'] => ({
        kind: 'not_started',
        reason: startsOn === null ? 'unscheduled' : startsOn > TODAY ? 'scheduled' : 'starting',
      });
      // The imports, drafted as the import's Action would: a new organization and project, and an
      // existing project whose open TODO the draft repeats. The backend's marks are recomputed on
      // every write, and registering creates what the draft names.
      const imports = new Map<string, TodoImportView>();
      const importStarts: TodoImportStartRequest[] = [];
      const createRequests: TodoCreateRequest[] = [];
      const placeRequests: TodoPlaceRequest[] = [];
      // The folders the next folder dialogs choose, and the ones registered meanwhile.
      const folderPicks: string[] = [];
      const addedFolders: { project_ids: string[]; real_path: string }[] = [];
      Object.assign(window, {
        importStarts,
        createRequests,
        placeRequests,
        folderPicks,
        addedFolders,
      });
      type DraftGroups = {
        organization: string | null;
        project: string | null;
        todos: TodoImportView['groups'][number]['todos'];
      }[];
      const projectNamed = (name: string | null) =>
        projects.find((project) => project.display_name === name);
      const resolve = (groups: DraftGroups): TodoImportView['groups'] =>
        groups.map((group) => {
          const existing = projectNamed(group.project);
          return {
            organization:
              group.organization === null
                ? null
                : {
                    name: group.organization,
                    new: !organizations.some((o) => o.display_name === group.organization),
                  },
            project: group.project === null ? null : { name: group.project, new: !existing },
            todos: group.todos.map((line) => ({
              ...line,
              duplicate: items.some(
                (item) =>
                  item.state.kind !== 'done' &&
                  existing !== undefined &&
                  item.project_id === existing.project_id &&
                  item.text === line.text
              ),
            })),
          };
        });
      const answer = (importId: string): TodoImportResult => {
        const found = imports.get(importId);
        return found
          ? { kind: 'ok', result: found }
          : {
              kind: 'refused',
              refusal: { reason: 'not_found', group_index: null, todo_index: null },
            };
      };
      // Goals the form writes stay for the page's later reads, as the backend's do.
      const goals = new Map(initialGoals.map((goal) => [goal.project_id, goal]));
      const inFilter = (projectId: string | null, query: TodoProgressQuery) =>
        query.project === 'any' ||
        (query.project === 'no_project' ? projectId === null : projectId === query.project_id);
      // The page holding `on` (today without one), as the backend lays it out: the Monday-start
      // weeks of the month a row a day, or the year's twelve months.
      const pageStart = (query: TodoProgressQuery) => {
        const on = query.on ?? TODAY;
        return query.period === 'month' ? `${on.slice(0, 4)}-01-01` : `${on.slice(0, 7)}-01`;
      };
      const rowBounds = (query: TodoProgressQuery) => {
        const first = pageStart(query);
        const year = Number(first.slice(0, 4));
        const monthEnd = (month: number) =>
          new Date(Date.UTC(year, month + 1, 0)).toISOString().slice(0, 10);
        if (query.period === 'month')
          return Array.from({ length: 12 }, (_, i) => ({
            start: `${year}-${String(i + 1).padStart(2, '0')}-01`,
            end: monthEnd(i),
          }));
        const weekday = (date: string) => (new Date(`${date}T00:00:00Z`).getUTCDay() + 6) % 7;
        const last = monthEnd(Number(first.slice(5, 7)) - 1);
        const gridStart = shift(first, -weekday(first));
        const days = Math.round(
          (Date.parse(shift(last, 6 - weekday(last))) - Date.parse(gridStart)) / 86_400_000
        );
        return Array.from({ length: days + 1 }, (_, i) => ({
          start: shift(gridStart, i),
          end: shift(gridStart, i),
        }));
      };
      const goalProgress = (projectId: string, shown: ProgressRecordView[]): GoalProgress => {
        const goal = goals.get(projectId);
        if (!goal) return { kind: 'no_goal', project_id: projectId };
        if (goal.target === null) return { kind: 'no_target', goal };
        const { target } = goal;
        const counted = shown.filter(
          (record) => record.project_id === projectId && record.unit === target.unit
        );
        if (counted.length === 0) return { kind: 'no_records', goal, other_unit_record_ids: [] };
        const total = counted.reduce((sum, record) => sum + record.quantity, 0);
        return {
          kind: 'measured',
          goal,
          total,
          share: total / target.quantity,
          record_ids: counted.map((record) => record.record_id),
          other_unit_record_ids: [],
          expected_share: 0.4,
          deadline_passed: false,
          pace: {
            kind: 'projected',
            window_start: '2026-10-07',
            record_ids: counted.map((record) => record.record_id),
            per_day: 0.14,
            projected_on: '2026-12-15',
          },
        };
      };
      const progressPage = (query: TodoProgressQuery): TodoProgressPage => {
        const shown = records.filter(
          (record) => inScope(record.project_id, query) && inFilter(record.project_id, query)
        );
        const rows: ProgressPeriodView[] = rowBounds(query).map(({ start, end }) => {
          const within = (at: string) => at.slice(0, 10) >= start && at.slice(0, 10) <= end;
          return {
            start,
            end,
            record_ids: shown
              .filter((record) => within(record.recorded_at))
              .map((record) => record.record_id),
            checked: items.flatMap((item) =>
              item.state.kind === 'done' &&
              within(item.state.at) &&
              inScope(item.project_id, query) &&
              inFilter(item.project_id, query)
                ? [
                    {
                      todo_id: item.todo_id,
                      project_id: item.project_id,
                      text: item.text,
                      checked_at: item.state.at,
                    },
                  ]
                : []
            ),
          };
        });
        // One project's goal with or without one; otherwise each project in scope with one.
        const goalProjects =
          query.project === 'project'
            ? [query.project_id!]
            : query.project === 'any'
              ? projects
                  .filter((p) => goals.has(p.project_id) && inScope(p.project_id, query))
                  .map((p) => p.project_id)
              : [];
        return {
          today: TODAY,
          period: query.period,
          page_start: pageStart(query),
          rows,
          goals: goalProjects.map((projectId) => goalProgress(projectId, shown)),
          records: shown,
        };
      };
      Object.defineProperty(window, 'electron', {
        value: {
          ipcRenderer: { on: () => noop, send: noop },
          process: { platform: 'darwin', env: { NODE_ENV: 'test' } },
          workspaceSettings: {
            get: async () => ({
              read_access_scope: 'workspace',
              organizations,
              projects,
              // 見積もり's folders, managed in a dialog from its menu, and those added since.
              folders: [
                ...['/Users/me/Developer/clients/xer/estimates', '/Users/me/Documents/xer'].map(
                  (path) => ({ real_path: path, project_ids: ['estimate'] })
                ),
                ...addedFolders,
              ].map((folder, index) => ({
                folder_id: `folder-${index}`,
                display_name: folder.real_path.split('/').pop(),
                real_path: folder.real_path,
                canonical_real_path: folder.real_path,
                organization_ids: [],
                project_ids: folder.project_ids,
              })),
            }),
            selectFolder: async () => {
              const path = folderPicks.shift();
              return path ? { canceled: false, path } : { canceled: true, path: null };
            },
            createFolder: async (input: { realPath: string; projectIds: string[] }) => {
              // A folder this computer cannot read is refused by the backend.
              if (input.realPath.endsWith('/unreadable')) throw new Error('refused');
              addedFolders.push({ real_path: input.realPath, project_ids: input.projectIds });
              return {
                folder_id: `folder-added-${addedFolders.length}`,
                display_name: input.realPath.split('/').pop(),
                real_path: input.realPath,
                canonical_real_path: input.realPath,
                organization_ids: [],
                project_ids: input.projectIds,
              };
            },
            createOrganization: async (input: {
              displayName: string;
              iconDataUrl: string | null;
            }) => {
              const created = {
                organization_id: 'labs',
                display_name: input.displayName,
                icon_data_url: input.iconDataUrl,
              };
              organizations.push(created);
              return created;
            },
            createProject: async (input: { displayName: string; organizationIds: string[] }) => {
              const created = {
                project_id: `project-${projects.length}`,
                display_name: input.displayName,
                sort_order: projects.length,
                organization_ids: input.organizationIds,
              };
              projects.push(created);
              return created;
            },
          },
          auth: {
            getState: async () => ({
              authStatus: 'authenticated',
              isLoggedIn: true,
              user: { id: 'user-1', email: 'e2e@example.com' },
              runtimeState: {
                status: 'ready',
                message: null,
                owner: { id: 'user-1', kind: 'account' },
              },
            }),
            onStateChanged: () => noop,
          },
          onboarding: { getState: async () => ({ status: 'completed' }) },
          aiConnection: { getState: () => new Promise(() => {}), onChanged: () => noop },
          shortcut: { getState: async () => ({ accelerator: 'Alt+Space', failure: null }) },
          chat: {
            listItems: async () => ({ items: [], next_cursor: null }),
            onItemAppended: () => noop,
            onTurnState: () => noop,
            getTurnState: async () => null,
          },
          orchestration: {
            onStatus: () => noop,
            onEvent: () => noop,
            acceptAction: async (request: AcceptActionRequest) => {
              document.documentElement.dataset.accepted = JSON.stringify(request);
            },
          },
          history: {
            fetch: async () => ({
              data: [
                {
                  kind: 'conversation',
                  action_id: 'action-research',
                  title: '競合 3 社の料金ページを調べる',
                  updated_at: new Date().toISOString(),
                  status: 'idle',
                  latest_completion_event_id: null,
                  status_line: null,
                  artifact_names: [],
                },
              ],
              nextCursor: null,
              unreadActionIds: [],
              error: null,
              errorCode: null,
            }),
            readItem: async () => null,
            onChanged: () => noop,
            openNewConversation: async () => undefined,
            deleteItem: async () => ({ ok: true }),
          },
          todos: {
            // The backend's order: as added or by due date (none last), checked ones in place.
            list: async (query: TodoListQuery): Promise<TodoListResult> => {
              const dueKey = (item: TodoView) =>
                query.sort === 'due' ? (item.due?.date ?? '9999-12-31') : '';
              const ordered = [...items].sort((a, b) => dueKey(a).localeCompare(dueKey(b)));
              const page = {
                today: TODAY,
                items: ordered.filter((item) =>
                  inScope(item.project_id, query, item.organization_id)
                ),
              };
              return { page, unreadTodoIds: [] };
            },
            // Writes change the TODOs the next read returns, as the backend's do.
            create: async (request: TodoCreateRequest) => {
              createRequests.push(request);
              const added: TodoView = {
                todo_id: `t-added-${items.length}`,
                project_id: request.project_id,
                organization_id: request.organization_id,
                text: request.text,
                author: 'user',
                origin: { kind: 'written' },
                starts_on: request.starts_on === undefined ? TODAY : request.starts_on,
                due: request.due,
                state: { kind: 'not_started', reason: 'starting' },
                deletion_request: null,
                auto_completion: null,
                appended: [],
                conversation: { kind: 'none' },
              };
              added.state = notStarted(added.starts_on);
              items.push(added);
              return { kind: 'ok', result: added };
            },
            delete: async ({ todo_id }: { todo_id: string }) => {
              items.splice(
                items.findIndex((item) => item.todo_id === todo_id),
                1
              );
              return { kind: 'ok', result: null };
            },
            setDue: async ({ todo_id, due }: TodoDueRequest) => {
              const item = items.find((candidate) => candidate.todo_id === todo_id)!;
              item.due = due;
              return { kind: 'ok', result: item };
            },
            setPlace: async (request: TodoPlaceRequest) => {
              placeRequests.push(request);
              const item = items.find((candidate) => candidate.todo_id === request.todo_id)!;
              item.project_id = request.project_id;
              item.organization_id = request.organization_id;
              return { kind: 'ok', result: item };
            },
            setStart: async ({ todo_id, starts_on }: TodoStartRequest) => {
              const item = items.find((candidate) => candidate.todo_id === todo_id)!;
              item.starts_on = starts_on;
              // As the backend: a start past today, or none, puts started work back until then;
              // today or earlier only moves the date.
              if (
                item.state.kind === 'not_started' ||
                (item.state.kind !== 'done' && (starts_on === null || starts_on > TODAY))
              )
                item.state = notStarted(starts_on);
              return { kind: 'ok', result: item };
            },
            listDeleted: async (query: TodoScopeQuery) =>
              deleted.filter((item) => inScope(item.project_id, query)),
            progress: async (query: TodoProgressQuery) => progressPage(query),
            setGoal: async ({ project_id, ...goal }: TodoGoalRequest) => {
              // The contract refuses a goal with neither words nor a target before this.
              const saved = {
                ...goal,
                project_id,
                set_at: goals.get(project_id)?.set_at ?? '2026-11-04T03:00:00.000Z',
              } as GoalView;
              goals.set(project_id, saved);
              return { kind: 'ok', result: saved };
            },
            clearGoal: async ({ project_id }: TodoProjectRefRequest) => {
              goals.delete(project_id);
              return { kind: 'ok', result: null };
            },
            deleteProgressRecord: async () => undefined,
            // The request's conversation is still going, so the backend keeps the TODO.
            answerDeletion: async () => ({ kind: 'refused', code: 'TODO_BUSY' }),
            onChanged: () => noop,
          },
          todoImports: {
            start: async (request: TodoImportStartRequest) => {
              importStarts.push(request);
              const line = (text: string, due: string | null = null) => ({
                text,
                due,
                starts_on: null,
                duplicate: false,
                keep_duplicate: false,
              });
              const organizationScope = request.scope === 'organization';
              imports.set(request.import_id, {
                import_id: request.import_id,
                scope: request.scope,
                organization_id: request.organization_id ?? null,
                revision: 1,
                state: 'open',
                action_id: 'action-import',
                groups: resolve([
                  ...(organizationScope
                    ? []
                    : [
                        {
                          organization: '取引先 B',
                          project: 'サイト改修',
                          todos: [
                            line('トップページの文言を直す', '2026-11-30'),
                            line('問い合わせフォームを直す'),
                          ],
                        },
                      ]),
                  {
                    organization: 'Xer',
                    project: '見積もり',
                    todos: [line('見積書を再提出する'), line('値引きの条件をまとめる')],
                  },
                ]),
                issue: null,
                result: null,
              });
              return answer(request.import_id);
            },
            // The open ones started in the scope, newest first, named by the first line sent.
            listOpen: async (query: TodoScopeQuery) =>
              [...imports.values()]
                .filter(
                  (found) =>
                    found.state === 'open' &&
                    (query.scope === 'all' ||
                      (query.scope === 'organization'
                        ? found.organization_id === query.organization_id
                        : found.scope === 'no_organization'))
                )
                .reverse()
                .map((found) => {
                  const sent = importStarts.find((start) => start.import_id === found.import_id)!;
                  const text =
                    sent.text?.trim() || (sent.files ?? []).map((f) => f.name).join(', ');
                  return {
                    import_id: found.import_id,
                    request: text.split('\n')[0],
                    started_at: '2026-11-04T03:00:00.000Z',
                  };
                }),
            read: async ({ import_id }: TodoImportRefRequest) => answer(import_id),
            write: async ({ import_id, expected_revision, draft }: TodoImportWriteRequest) => {
              const current = imports.get(import_id)!;
              if (current.revision !== expected_revision)
                return {
                  kind: 'refused',
                  refusal: { reason: 'stale_revision', group_index: null, todo_index: null },
                };
              imports.set(import_id, {
                ...current,
                revision: current.revision + 1,
                groups: resolve(
                  draft.groups.map((group) => ({
                    ...group,
                    todos: group.todos.map((todo) => ({
                      text: todo.text,
                      due: todo.due ?? null,
                      starts_on: todo.starts_on ?? null,
                      duplicate: false,
                      keep_duplicate: todo.keep_duplicate ?? false,
                    })),
                  }))
                ),
              });
              return answer(import_id);
            },
            register: async ({ import_id }: TodoImportRegisterRequest) => {
              const current = imports.get(import_id)!;
              const todoIds: string[] = [];
              for (const group of current.groups) {
                let organizationId = organizations.find(
                  (o) => o.display_name === group.organization?.name
                )?.organization_id;
                if (group.organization && organizationId === undefined) {
                  organizationId = `org-${organizations.length}`;
                  organizations.push({
                    organization_id: organizationId,
                    display_name: group.organization.name,
                  });
                }
                let project = projectNamed(group.project?.name ?? null);
                if (group.project && project === undefined) {
                  project = {
                    project_id: `project-${projects.length}`,
                    display_name: group.project.name,
                    sort_order: projects.length,
                    organization_ids: organizationId === undefined ? [] : [organizationId],
                  };
                  projects.push(project);
                }
                for (const line of group.todos) {
                  if (line.duplicate && !line.keep_duplicate) continue;
                  const todoId = `t-imported-${items.length}`;
                  todoIds.push(todoId);
                  items.push({
                    todo_id: todoId,
                    project_id: project?.project_id ?? null,
                    organization_id: null,
                    text: line.text,
                    author: 'user',
                    origin: { kind: 'written' },
                    starts_on: null,
                    due: line.due === null ? null : { date: line.due, repeat: 'none' },
                    state: notStarted(null),
                    deletion_request: null,
                    auto_completion: null,
                    appended: [],
                    conversation: { kind: 'none' },
                  });
                }
              }
              imports.set(import_id, {
                ...current,
                state: 'registered',
                result: {
                  organization_ids: [],
                  project_ids: [],
                  todo_ids: todoIds,
                  skipped_duplicates: 0,
                },
              });
              return answer(import_id);
            },
            cancel: async ({ import_id }: TodoImportRefRequest) => {
              imports.set(import_id, { ...imports.get(import_id)!, state: 'canceled' });
              return answer(import_id);
            },
          },
          suggestions: {
            read: async ({ suggestionId }: { suggestionId: string }) =>
              suggestionId === suggestion.suggestionId ? suggestion : new Promise(() => {}),
            onSnapshot: () => noop,
            readRating: async () => ({ rating: null, deletableTodoId: null }),
            rate: async ({ rating }: { rating: unknown }) => ({ rating, deletableTodoId: null }),
          },
          agentOverlay: {},
          // No schedules unless a test sets them (a TODO is then deleted at once); a switch
          // changes the one it names.
          hooks: {
            list: async () => ({
              hooks: (window as unknown as { schedules?: object[] }).schedules ?? [],
              recording_ready: true,
              watched_message_services: [],
            }),
            setEnabled: async ({ hook_id, enabled }: { hook_id: string; enabled: boolean }) => {
              const target = window as unknown as {
                schedules: { hook_id: string; enabled: boolean }[];
              };
              target.schedules = target.schedules.map((hook) =>
                hook.hook_id === hook_id ? { ...hook, enabled } : hook
              );
            },
          },
          actions: {
            // The Action panes' reads stay pending: these tests look at what opens them.
            openConversation: () => new Promise(() => {}),
            onConversationUpdated: (callback: (update: ActionLiveUpdate) => void) => {
              const listener = (event: Event) =>
                callback((event as CustomEvent<ActionLiveUpdate>).detail);
              window.addEventListener('test:conversation', listener);
              return () => window.removeEventListener('test:conversation', listener);
            },
            attachFile: async ({ bytes, name }: { bytes: ArrayBuffer; name: string }) => ({
              attachmentId: '6f1c7a64-5d1e-4c4b-9b5b-3d0d7c3f2a10',
              name,
              byteSize: bytes.byteLength,
            }),
            attachImage: async () => ({ kind: 'rejected', reason: 'failed' }),
            discardAttachment: async () => undefined,
          },
        },
      });
    },
    {
      organizations: ORGANIZATIONS,
      projects: PROJECTS,
      items: ITEMS,
      deleted: DELETED,
      suggestion,
      initialGoals: GOALS,
      records: RECORDS,
    }
  );
  await installTaskDrafts(page);
  await page.goto(`${baseUrl}#/history${search}`);
}

async function capture(page: Page, info: TestInfo, name: string) {
  if (!screenshotsRequested) return waitForAnimationsToSettle(page);
  for (const scheme of ['dark', 'light'] as const) {
    await page.emulateMedia({ colorScheme: scheme });
    await waitForAnimationsToSettle(page);
    await saveScreenshot(page, info, `${name}-${scheme}`);
  }
}

const createRequests = (page: Page) =>
  page.evaluate(
    () => (window as unknown as { createRequests: TodoCreateRequest[] }).createRequests
  );

const projectAddButton = (page: Page) =>
  page.locator('.todo-project-add').getByRole('button', { name: 'プロジェクトを追加' });
const sidebarOf = (page: Page) => page.getByRole('complementary', { name: 'TODO', exact: true });
const railOf = (page: Page) => page.getByRole('group', { name: '組織' });
const groups = (page: Page) => page.locator('section.todo-group');
/** Every organization's TODOs, as one list. */
const allList = (page: Page) => page.getByRole('list', { name: 'すべての TODO' });
const chipsOf = (row: Locator) => row.locator('.todo-row__chip');
const rowOf = (scope: Page | Locator, text: string) =>
  scope.getByRole('listitem').filter({ hasText: text });
const hasNoSideScroll = (page: Page) =>
  page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth);

test('the home lists every organization’s TODOs newest first with their places, with the rail and the sidebar', async ({
  page,
}, info) => {
  await openHome(page);
  await expect(page.getByRole('region', { name: 'すべての TODO' })).toBeVisible();
  await expect(page.locator('.todo-screen__summary')).toHaveText('2 / 7 完了');
  const sort = page.getByRole('combobox', { name: '並び順' });
  await expect(sort).toHaveValue('added');
  await expect(sort.locator('option:checked')).toHaveText('新しい順');

  // The rail: the organizations in place of Home, then Settings.
  const rail = railOf(page);
  await expect(rail.getByRole('button')).toHaveText(['', 'X', 'W', 'なし']);
  await expect(rail.getByRole('button', { name: 'すべての組織' })).toHaveAttribute(
    'aria-pressed',
    'true'
  );
  await expect(rail.getByRole('button', { name: 'Xer' })).toHaveAttribute('aria-pressed', 'false');
  await expect(page.getByRole('navigation').getByRole('button', { name: '設定' })).toBeVisible();
  await expect(page.getByRole('button', { name: 'ホーム' })).toHaveCount(0);

  // One list, no group per place: newest first, done ones in their places.
  await expect(groups(page)).toHaveCount(0);
  const estimate = allList(page);
  await expect(estimate.locator('.todo-row__text')).toHaveText([
    'ふるさと納税の上限を調べる',
    '粗大ごみの申し込み',
    'リリースノートの下書きを書く',
    '古いブランチを消す',
    '来週の面接の質問リストを作る',
    '名刺 40 枚を入れておく',
    '見積書を再提出する',
  ]);
  // Each row names its organization and project, the ones it has, in a chip of its own.
  await expect(chipsOf(rowOf(estimate, '見積書を再提出する'))).toHaveText(['Xer › 見積もり']);
  await expect(chipsOf(rowOf(estimate, '粗大ごみの申し込み'))).toHaveText(['家のこと']);
  await expect(
    estimate.getByRole('button', { name: '組織・プロジェクト Xer › 見積もり: 見積書を再提出する' })
  ).toBeVisible();
  await expect(
    estimate.getByRole('button', { name: '見積書を再提出する', exact: true })
  ).toBeVisible();
  await expect(estimate.getByRole('checkbox', { name: '名刺 40 枚を入れておく' })).toBeChecked();
  // Each row says where it stands in a word, and its due day.
  const resubmit = rowOf(estimate, '見積書を再提出する');
  await expect(resubmit.locator('.todo-row__state')).toHaveText('途中まで');
  await expect(
    resubmit.getByRole('button', { name: '期限 11/6(金): 見積書を再提出する' })
  ).toHaveText('11/6(金)');
  await expect(rowOf(page, '古いブランチを消す').locator('.todo-row__state')).toHaveText(
    '削除推奨'
  );
  // The list starts with the one line a TODO is written on, which adds to no place (その他).
  await expect(page.locator('.todo-new-line')).toHaveCount(1);
  const newLine = estimate.getByRole('textbox', { name: 'その他に TODO を追加' });
  await expect(newLine).toHaveAttribute('placeholder', 'TODO を追加');
  await expect(estimate.getByRole('listitem').first()).toContainText('期限なし');
  await expect(estimate.getByRole('listitem').first().getByRole('textbox')).toHaveCount(1);
  // Every row, the new lines too, is one line.
  const heights = await page
    .locator('.todo-row')
    .evaluateAll((rows) => rows.map((row) => row.getBoundingClientRect().height));
  expect(new Set(heights)).toEqual(new Set([40]));

  // The sidebar: all TODOs (current), the projects with their open counts, and deleted; the
  // search, the chat and the other conversations are off.
  const sidebar = sidebarOf(page);
  await expect(sidebar.getByRole('button', { name: 'すべての TODO' })).toHaveAttribute(
    'aria-current',
    'true'
  );
  await expect(
    sidebar.getByRole('button', { name: 'プロダクト', exact: true })
  ).toHaveAccessibleDescription('未完了 2 件');
  await expect(sidebar.getByRole('button', { name: '削除した TODO' })).toBeVisible();
  await expect(sidebar.getByRole('searchbox')).toHaveCount(0);
  await expect(sidebar.getByRole('button', { name: 'チャット', exact: true })).toHaveCount(0);
  await expect(sidebar.getByRole('heading', { level: 2, name: 'そのほかの会話' })).toHaveCount(0);
  await expect(sidebar.getByRole('button', { name: /^競合 3 社の料金ページを調べる/ })).toHaveCount(
    0
  );
  expect(await hasNoSideScroll(page)).toBe(true);
  await capture(page, info, 'list-all');

  // The keyboard reaches a row's check and shows where it is.
  await estimate.getByRole('checkbox', { name: '見積書を再提出する' }).focus();
  await page.keyboard.press('Shift+Tab');
  await page.keyboard.press('Tab');
  await expect(estimate.getByRole('checkbox', { name: '見積書を再提出する' })).toBeFocused();
  await capture(page, info, 'list-focus');
  // From the new line, Tab reaches the line's place and due day, then the first row.
  await newLine.focus();
  await page.keyboard.press('Tab');
  await expect(
    estimate.getByRole('button', { name: '組織・プロジェクトを選ぶ: その他に TODO を追加' })
  ).toBeFocused();
  await page.keyboard.press('Tab');
  await expect(
    estimate.getByRole('button', { name: '期限なし: その他に TODO を追加' })
  ).toBeFocused();
  await page.keyboard.press('Tab');
  await expect(
    estimate.getByRole('checkbox', { name: 'ふるさと納税の上限を調べる' })
  ).toBeFocused();
});

test('a row’s place chip moves its TODO, and the new line adds to the place picked for one TODO', async ({
  page,
}, info) => {
  await openHome(page);
  const list = allList(page);

  // A TODO in no place shows ＋ プロジェクト only on its row's hover or focus.
  const unplaced = list.getByRole('button', {
    name: '組織・プロジェクトを選ぶ: ふるさと納税の上限を調べる',
  });
  await expect(unplaced).toHaveText('＋ プロジェクト');
  await expect(unplaced).toHaveCSS('opacity', '0');
  await rowOf(list, 'ふるさと納税の上限を調べる').hover();
  await expect(unplaced).toHaveCSS('opacity', '1');

  // A chip opens every place, its own picked, and the keyboard moves the TODO to another.
  const chip = list.getByRole('button', {
    name: '組織・プロジェクト Xer › 見積もり: 見積書を再提出する',
  });
  await chip.click();
  const menu = page.getByRole('menu', { name: '組織・プロジェクト' });
  await expect(menu.getByRole('menuitemradio')).toHaveText([
    'Xer › 見積もり',
    'Xer › 採用',
    'Xer',
    'Wakakusa › プロダクト',
    'Wakakusa',
    '家のこと',
    'その他',
  ]);
  await expect(menu.getByRole('menuitemradio', { name: 'Xer › 見積もり' })).toBeFocused();
  await capture(page, info, 'place-menu');
  await page.keyboard.press('ArrowDown');
  await page.keyboard.press('ArrowDown');
  await page.keyboard.press('ArrowDown');
  await page.keyboard.press('Enter');
  await expect(menu).toBeHidden();
  const moved = list.getByRole('button', {
    name: '組織・プロジェクト Wakakusa › プロダクト: 見積書を再提出する',
  });
  await expect(moved).toBeFocused();
  expect(
    await page.evaluate(
      () => (window as unknown as { placeRequests: TodoPlaceRequest[] }).placeRequests
    )
  ).toEqual([{ todo_id: 't-resubmit', project_id: 'product', organization_id: null }]);
  // Escape closes the places with the TODO where it is, and the focus back on its chip.
  await page.keyboard.press('Enter');
  await expect(menu).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(menu).toBeHidden();
  await expect(moved).toBeFocused();

  // The new line's TODO goes where its chip says, and the next one to その他 again.
  const line = list.getByRole('textbox', { name: 'その他に TODO を追加' });
  await line.fill('採用ページの文言を見直す');
  await list
    .getByRole('button', { name: '組織・プロジェクトを選ぶ: その他に TODO を追加' })
    .click();
  await menu.getByRole('menuitemradio', { name: 'Xer › 採用' }).click();
  const placedLine = list.getByRole('textbox', { name: 'Xer › 採用に TODO を追加' });
  await expect(list.locator('.todo-new-line .todo-row__chip')).toHaveText('Xer › 採用');
  await capture(page, info, 'new-line-place');
  await placedLine.press('Enter');
  await expect(chipsOf(rowOf(list, '採用ページの文言を見直す'))).toHaveText(['Xer › 採用']);
  expect((await createRequests(page)).at(-1)).toMatchObject({
    text: '採用ページの文言を見直す',
    project_id: 'hiring',
    organization_id: null,
  });
  await expect(line).toBeFocused();
  await expect(list.locator('.todo-new-line .todo-row__chip')).toHaveText('＋ プロジェクト');
});

test('a failed add stays told under the new line while another organization or project is picked', async ({
  page,
}) => {
  await openHome(page);
  const list = allList(page);
  // The add answers only when the test says so, refused.
  await page.evaluate(() => {
    const target = window as unknown as {
      electron: { todos: { create: () => Promise<unknown> } };
      refuseAdd: () => void;
    };
    target.electron.todos.create = () =>
      new Promise((resolve) => {
        target.refuseAdd = () => resolve({ kind: 'refused', code: 'PROJECT_NOT_FOUND' });
      });
  });
  const menu = page.getByRole('menu', { name: '組織・プロジェクト' });
  const chip = list.locator('.todo-new-line .todo-row__chip');
  const line = list.getByRole('textbox', { name: 'その他に TODO を追加' });
  await line.fill('採用ページの文言を見直す');
  await chip.click();
  await menu.getByRole('menuitemradio', { name: 'Xer › 採用' }).click();
  await list.getByRole('textbox', { name: 'Xer › 採用に TODO を追加' }).press('Enter');
  await chip.click();
  await menu.getByRole('menuitemradio', { name: 'Wakakusa', exact: true }).click();
  await page.evaluate(() => (window as unknown as { refuseAdd: () => void }).refuseAdd());
  await expect(list.locator('.todo-screen__failure-row')).toHaveText(
    'このプロジェクトはもうありません。'
  );
  await expect(list.getByRole('textbox', { name: 'Wakakusaに TODO を追加' })).toHaveValue(
    '採用ページの文言を見直す'
  );
});

test('a selected TODO opens its conversation in the list’s place, where a reply accepts the suggestion', async ({
  page,
}, info) => {
  await openHome(page);
  const list = page.getByRole('region', { name: 'すべての TODO' });
  // Hidden with the list, it still marks the TODO open.
  const row = page.getByRole('button', {
    name: /^来週の面接の質問リストを作る/,
    includeHidden: true,
  });
  await row.click();
  await expect(page).toHaveURL(/#\/history\?todo=t-questions$/);
  await expect(list).toBeHidden();
  await expect(row).toHaveAttribute('aria-current', 'true');
  const pane = page.getByRole('region', { name: '来週の面接の質問リストを作る' });
  await expect(pane.getByText(/職務経歴書と募集要項から/)).toBeVisible();
  const reply = pane.getByRole('textbox', { name: 'メッセージ' });
  await expect(reply).toHaveAttribute('placeholder', '返信を入力');
  await expect(pane.getByRole('button', { name: '送信' })).toBeDisabled();
  // A TODO's conversation is not in the dated list, so no History delete is offered for it.
  await expect(
    sidebarOf(page).getByRole('button', { name: /来週の面接の質問リストを作る/ })
  ).toHaveCount(0);
  expect(await hasNoSideScroll(page)).toBe(true);
  await capture(page, info, 'conversation');
  await reply.fill('志望動機を深掘りする質問も入れて');
  await reply.press('Enter');
  await expect(page.locator('html')).toHaveAttribute('data-accepted', /suggestion-questions/);
  expect(JSON.parse((await page.locator('html').getAttribute('data-accepted'))!)).toMatchObject({
    suggestionId: 'suggestion-questions',
    commandId: null,
    supplement: '志望動機を深掘りする質問も入れて',
  });

  // An Action's TODO opens its task pane, under the suggestion it began from.
  await page.getByRole('button', { name: '会話を閉じる' }).click();
  await page.getByRole('button', { name: /^リリースノートの下書きを書く/ }).click();
  const notes = page.getByRole('region', { name: 'リリースノートの下書きを書く' });
  await expect(notes).toBeVisible();
  await page.evaluate(
    (detail) => window.dispatchEvent(new CustomEvent('test:conversation', { detail })),
    actionFromSuggestion('action-notes')
  );
  await expect(notes.getByRole('region', { name: '提案' })).toContainText('リリースノートの下書き');
  await expect(notes.getByText('10 月分の変更点を下書きにまとめました。')).toBeVisible();
  await capture(page, info, 'action-from-suggestion');

  // Pantaray asks in the conversation whether to delete the TODO, and waits for 削除 or 残す.
  await page.getByRole('button', { name: '会話を閉じる' }).click();
  await page.getByRole('button', { name: /^古いブランチを消す/ }).click();
  const request = page
    .getByRole('region', { name: '古いブランチを消す' })
    .getByRole('region', { name: 'Pantaray からの確認' });
  await expect(request).toContainText('どれも main に取り込み済みで');
  await expect(request).toContainText('この TODO は削除しますか？');
  await expect(request.getByRole('button', { name: '削除' })).toBeVisible();
  await expect(request.getByRole('button', { name: '残す' })).toBeVisible();

  await page.getByRole('button', { name: '会話を閉じる' }).click();
  await expect(page).toHaveURL(/#\/history$/);
  await expect(list).toBeFocused();
});

test('task files stay on one row and later files can be opened from the keyboard', async ({
  page,
}, info) => {
  await page.setViewportSize({ width: 920, height: 740 });
  await openHome(page, '?todo=t-notes');
  const pane = page.getByRole('region', { name: 'リリースノートの下書きを書く' });
  await expect(pane).toBeVisible();

  const files = Array.from({ length: 8 }, (_, index) => `release-notes-part-${index + 1}.md`);
  const paragraphs = Array.from(
    { length: 18 },
    (_, index) =>
      `調査メモ ${index + 1}。今回の変更点と背景を整理し、公開前に確認する項目をまとめました。`
  );
  const finalOutput = [
    ...paragraphs,
    ...files.map((name) => `[${name}](pantaray-file:///work/${name})`),
  ].join('\n\n');
  await page.evaluate(
    (detail) => window.dispatchEvent(new CustomEvent('test:conversation', { detail })),
    actionFromSuggestion('action-notes', finalOutput)
  );

  const strip = pane.getByRole('group', { name: 'この作業の成果物' });
  const chips = strip.getByRole('button');
  await expect(chips).toHaveCount(files.length);
  expect(
    await chips.evaluateAll(
      (buttons) => new Set(buttons.map((button) => button.getBoundingClientRect().top)).size
    )
  ).toBe(1);
  expect(await strip.evaluate((el) => el.scrollWidth > el.clientWidth)).toBe(true);
  expect(await hasNoSideScroll(page)).toBe(true);
  await saveScreenshot(strip, info, 'task-files-first');

  await chips.first().focus();
  for (let index = 1; index < files.length; index += 1) {
    await page.keyboard.press('Tab');
  }
  const last = strip.getByRole('button', { name: /release-notes-part-8\.md/ });
  await expect(last).toBeFocused();
  await expect(last).toBeInViewport({ ratio: 1 });
  expect(await strip.evaluate((el) => el.scrollLeft)).toBeGreaterThan(0);
  await page.keyboard.press('Enter');
  await expect(pane.getByRole('region', { name: 'release-notes-part-8.md' })).toBeVisible();
  await expect(last).toHaveAttribute('aria-pressed', 'true');
  await expect(strip).toBeInViewport({ ratio: 1 });
  expect(await hasNoSideScroll(page)).toBe(true);
});

test('opening a file from the middle of a long answer keeps the conversation at the link', async ({
  page,
}) => {
  await openHome(page, '?todo=t-notes');
  const pane = page.getByRole('region', { name: 'リリースノートの下書きを書く' });
  await expect(pane).toBeVisible();
  const paragraph =
    '今回の変更点と背景を整理し、公開前に確認する項目をまとめました。文章の折り返しが増えても、会話で読んでいる箇所を見失わないように確認します。';
  const history = Array.from({ length: 24 }, (_, index) => `調査メモ ${index + 1}。 ${paragraph}`);
  const finalOutput = [
    ...history,
    '[確認資料を開く](pantaray-file:///work/release-notes.md)',
    ...history,
  ].join('\n\n');
  await page.evaluate(
    (detail) => window.dispatchEvent(new CustomEvent('test:conversation', { detail })),
    actionFromSuggestion('action-notes', finalOutput)
  );
  const link = pane.getByRole('link', { name: '確認資料を開く' });
  await expect(link).toBeAttached();
  await link.evaluate((element) => element.scrollIntoView({ block: 'center' }));
  await expect(link).toBeInViewport({ ratio: 1 });
  const before = await link.boundingBox();
  await link.click();
  await expect(pane.getByRole('region', { name: 'release-notes.md' })).toBeVisible();
  await expect(link).toBeInViewport({ ratio: 1 });
  const after = await link.boundingBox();
  expect(Math.abs(after!.y - before!.y)).toBeLessThanOrEqual(2);
});

test('the rail scopes the list to one organization, and a project shows its TODOs as one list', async ({
  page,
}, info) => {
  await openHome(page);
  await railOf(page).getByRole('button', { name: 'Xer' }).click();
  await expect(page).toHaveURL(/#\/history\?scope=organization:xer$/);
  await expect(railOf(page).getByRole('button', { name: 'Xer' })).toHaveAttribute(
    'aria-pressed',
    'true'
  );
  // Every place of the organization shows, its own TODOs in no project (その他) last even when
  // empty, then the button that adds a project.
  await expect(groups(page).locator('.todo-group__head')).toHaveText([
    /^見積もり1 \/ 2$/,
    /^採用0 \/ 1$/,
    /^その他$/,
  ]);
  await expect(projectAddButton(page)).toBeVisible();
  await capture(page, info, 'list-organization');

  // A group's new line heads its rows, adds to its project, and stays focused for the next line.
  const hiring = page.getByRole('region', { name: '採用' });
  const field = hiring.getByRole('textbox', { name: '採用に TODO を追加' });
  await expect(hiring.getByRole('listitem').first().getByRole('textbox')).toHaveCount(1);
  await field.fill('請求書の送り先をまとめる');
  await capture(page, info, 'new-line-typed');
  await field.press('Enter');
  await expect(field).toHaveValue('');
  await expect(field).toBeFocused();
  // The TODO added shows right under the line, newest first.
  await expect(hiring.getByRole('listitem').nth(1)).toContainText('請求書の送り先をまとめる');
  expect((await createRequests(page)).at(-1)).toMatchObject({
    project_id: 'hiring',
    organization_id: null,
    text: '請求書の送り先をまとめる',
    starts_on: '2026-11-04',
    due: null,
  });
  // Escape clears the line and leaves it.
  await field.fill('下書き');
  await field.press('Escape');
  await expect(field).toHaveValue('');
  await expect(field).not.toBeFocused();

  await sidebarOf(page).getByRole('button', { name: '見積もり', exact: true }).click();
  await expect(page).toHaveURL(/#\/history\?scope=organization:xer&project=project:estimate$/);
  // One project: its name names the list, and its TODOs are one list with no group heading.
  await expect(page.getByRole('region', { name: '見積もり', exact: true })).toBeVisible();
  await expect(groups(page)).toHaveCount(0);
  await expect(page.getByRole('list', { name: '見積もり' }).getByRole('checkbox')).toHaveCount(2);
  await expect(page.locator('.todo-screen__summary')).toHaveText('1 / 2 完了');
  // Its folders are not above the list; they are managed in a dialog from its menu.
  await expect(page.getByRole('list', { name: 'フォルダ' })).toHaveCount(0);
  const menu = sidebarOf(page).getByRole('button', { name: '見積もり のメニュー' });
  await menu.click();
  await page.getByRole('menuitem', { name: 'フォルダの管理' }).click();
  const dialog = page.getByRole('dialog', { name: '見積もり のフォルダ' });
  const folders = dialog.getByRole('list', { name: 'フォルダ' });
  await expect(folders.getByRole('listitem')).toHaveCount(2);
  await expect(
    folders.getByRole('button', { name: '/Users/me/Developer/clients/xer/estimates' })
  ).toBeVisible();
  await expect(dialog.getByRole('button', { name: 'フォルダを追加' })).toBeVisible();
  await capture(page, info, 'list-project-folders-dialog');
  await page.keyboard.press('Escape');
  await expect(dialog).toHaveCount(0);
  await expect(menu).toBeFocused();

  // A TODO's conversation opens in the one list's place.
  await page.getByRole('button', { name: /^見積書を再提出する/ }).click();
  await expect(page.getByRole('region', { name: '見積書を再提出する' })).toBeVisible();
  expect(await hasNoSideScroll(page)).toBe(true);
  await capture(page, info, 'list-project-conversation');
});

test('期限順 puts the TODOs by due date, done ones in place, and stays in the address', async ({
  page,
}, info) => {
  await openHome(page);
  const texts = (scope: Locator) => scope.locator('.todo-row__text');
  await expect(texts(allList(page)).first()).toHaveText('ふるさと納税の上限を調べる');

  const sort = page.getByRole('combobox', { name: '並び順' });
  await sort.focus();
  await sort.selectOption({ label: '期限順' });
  await expect(page).toHaveURL(/#\/history\?sort=due$/);
  // Every organization's TODOs keep the backend's order: by due date, none last.
  await expect(texts(allList(page))).toHaveText([
    'リリースノートの下書きを書く',
    '見積書を再提出する',
    '粗大ごみの申し込み',
    '名刺 40 枚を入れておく',
    '来週の面接の質問リストを作る',
    '古いブランチを消す',
    'ふるさと納税の上限を調べる',
  ]);
  await expect(sort).toBeFocused();
  await capture(page, info, 'list-due');

  // The order chosen is kept for a project's list and after a reload.
  await sidebarOf(page).getByRole('button', { name: 'プロダクト', exact: true }).click();
  await expect(page).toHaveURL(/#\/history\?project=project:product&sort=due$/);
  await page.reload();
  await expect(page.getByRole('combobox', { name: '並び順' })).toHaveValue('due');
  await expect(texts(page.getByRole('list', { name: 'プロダクト' }))).toHaveText([
    'リリースノートの下書きを書く',
    '古いブランチを消す',
  ]);
});

test('a project’s TODO opens in its list’s place, which starts with the line that adds to it', async ({
  page,
}, info) => {
  await openHome(page, '?project=project:hiring&todo=t-questions');
  const pane = page.getByRole('region', { name: '来週の面接の質問リストを作る' });
  await expect(pane.getByRole('textbox', { name: 'メッセージ' })).toBeVisible();
  expect(await hasNoSideScroll(page)).toBe(true);
  await capture(page, info, 'project-conversation');
  await pane.getByRole('button', { name: '会話を閉じる' }).click();
  await expect(
    page
      .getByRole('list', { name: '採用' })
      .getByRole('listitem')
      .first()
      .getByRole('textbox', { name: '採用に TODO を追加' })
  ).toBeVisible();
});

test('a row’s start and due day change on one calendar, also for a TODO just added', async ({
  page,
}, info) => {
  await openHome(page);
  const estimate = allList(page);
  // Pantaray started on it: its due day opens first, and its start can move too.
  const due = estimate.getByRole('button', { name: '期限 11/6(金): 見積書を再提出する' });
  await due.click();
  const picker = page.getByRole('dialog', { name: '開始日と期限' });
  await expect(picker.getByRole('button', { name: '2026年11月6日(金)' })).toBeFocused();
  await expect(picker.getByRole('button', { name: '期限 11/6(金)' })).toHaveAttribute(
    'aria-pressed',
    'true'
  );
  await expect(picker.getByRole('button', { name: '開始 10/26(月)' })).toBeVisible();
  const [trigger, panel] = await Promise.all([due.boundingBox(), picker.boundingBox()]);
  expect(panel!.y).toBeGreaterThan(trigger!.y + trigger!.height);
  expect(panel!.x + panel!.width).toBeLessThanOrEqual(trigger!.x + trigger!.width + 1);
  await capture(page, info, 'started-picker');
  await page.keyboard.press('Escape');
  await expect(picker).toBeHidden();
  await expect(due).toBeFocused();

  // The arrow keys move over the days and Enter picks one; focus returns to the row's due day.
  await due.click();
  await expect(picker.getByRole('button', { name: '2026年11月6日(金)' })).toBeFocused();
  await page.keyboard.press('ArrowLeft');
  await expect(picker.getByRole('button', { name: '2026年11月5日(木)' })).toBeFocused();
  await page.keyboard.press('Enter');
  const moved = estimate.getByRole('button', { name: '期限 11/5(木): 見積書を再提出する' });
  await expect(moved).toBeFocused();
  await moved.click();
  await picker.getByRole('button', { name: '期限なし' }).click();
  const noDue = estimate.getByRole('button', { name: '期限なし: 見積書を再提出する' });
  await expect(noDue).toBeFocused();

  // Its start moved past today, the work waits for that day, and the row says when.
  await noDue.click();
  await picker.getByRole('button', { name: '開始 10/26(月)' }).click();
  await picker.getByRole('button', { name: '2026年11月9日(月)' }).click();
  await page.keyboard.press('Escape');
  const resubmit = rowOf(estimate, '見積書を再提出する');
  await expect(
    resubmit.getByRole('button', { name: '開始日 11/9(月)から: 見積書を再提出する' })
  ).toHaveText('11/9(月)から');
  await capture(page, info, 'started-moved-later');

  // A TODO added from the list's line starts today with no due day.
  const hiring = allList(page);
  const line = hiring.getByRole('textbox', { name: 'その他に TODO を追加' });
  await line.fill('面接官の日程を押さえる');
  await line.press('Enter');
  await expect(line).toHaveValue('');
  const added = rowOf(hiring, '面接官の日程を押さえる');
  await expect(
    added.getByRole('button', { name: '期限なし: 面接官の日程を押さえる' })
  ).toBeVisible();

  // From its state, the first click picks the start, the second the due day, which closes the
  // panel and returns the focus.
  const soon = added.getByRole('button', { name: '開始日 まもなく: 面接官の日程を押さえる' });
  await soon.click();
  await picker.getByRole('button', { name: '2026年11月9日(月)' }).click();
  await picker.getByRole('button', { name: '2026年11月18日(水)' }).hover();
  await expect(picker.getByRole('button', { name: '2026年11月12日(木)' })).toHaveAttribute(
    'data-range',
    'between'
  );
  await capture(page, info, 'range-picker');
  await picker.getByRole('button', { name: '2026年11月18日(水)' }).click();
  await expect(picker).toBeHidden();
  const start = added.getByRole('button', { name: '開始日 11/9(月)から: 面接官の日程を押さえる' });
  await expect(start).toBeFocused();
  await expect(
    added.getByRole('button', { name: '期限 11/18(水): 面接官の日程を押さえる' })
  ).toBeVisible();

  // The start changes again from the same word; a panel let go keeps the pick.
  await start.click();
  await picker.getByRole('button', { name: '2026年11月4日(水)' }).click();
  await page.keyboard.press('Escape');
  await expect(soon).toBeFocused();
  await expect(
    added.getByRole('button', { name: '期限 11/18(水): 面接官の日程を押さえる' })
  ).toBeVisible();

  // 開始を未定にする leaves it with no start until a date is set again from the same word.
  await soon.click();
  await picker.getByRole('button', { name: '開始を未定にする' }).click();
  await expect(
    added.getByRole('button', { name: '開始日未定: 面接官の日程を押さえる' })
  ).toBeFocused();
});

test('the deleted TODOs list what can still be restored', async ({ page }, info) => {
  await openHome(page);
  await sidebarOf(page).getByRole('button', { name: '削除した TODO' }).click();
  await expect(page).toHaveURL(/#\/history\?view=deleted$/);
  await expect(page.getByRole('region', { name: '削除した TODO' })).toBeVisible();
  await expect(sidebarOf(page).getByRole('button', { name: '削除した TODO' })).toHaveAttribute(
    'aria-current',
    'true'
  );
  await expect(page.getByRole('button', { name: '戻す: 旧版の見積書を整理する' })).toBeVisible();
  await expect(page.getByText('あと 1 日で完全に消えます')).toBeVisible();
  await capture(page, info, 'deleted');
});

test('a narrow window stacks the conversation under the list header, with nothing scrolling sideways', async ({
  page,
}, info) => {
  await page.setViewportSize({ width: 900, height: 820 });
  await openHome(page);
  await expect(page.getByRole('region', { name: 'すべての TODO' })).toBeVisible();
  expect(await hasNoSideScroll(page)).toBe(true);
  await capture(page, info, 'narrow-list');

  await page.getByRole('button', { name: /^来週の面接の質問リストを作る/ }).click();
  const pane = page.getByRole('region', { name: '来週の面接の質問リストを作る' });
  await expect(pane.getByRole('button', { name: '送信' })).toBeVisible();
  // The list makes room; its close button brings it back.
  await expect(page.getByRole('checkbox', { name: '名刺 40 枚を入れておく' })).toBeHidden();
  expect(await hasNoSideScroll(page)).toBe(true);
  await capture(page, info, 'narrow-conversation');
  await page.getByRole('button', { name: '会話を閉じる' }).click();
  await expect(page.getByRole('checkbox', { name: '名刺 40 枚を入れておく' })).toBeVisible();
});

test('a narrow window tells a failed answer to Pantaray’s deletion request in the conversation', async ({
  page,
}, info) => {
  await page.setViewportSize({ width: 960, height: 820 });
  await openHome(page);
  await page.getByRole('button', { name: /^古いブランチを消す/ }).click();
  const request = page.getByRole('region', { name: 'Pantaray からの確認' });
  await request.getByRole('button', { name: '削除' }).click();
  // The list is hidden at this width; the failure is told under the request, and only there.
  const alerts = page.getByRole('alert');
  await expect(alerts).toHaveCount(1);
  await expect(request.getByRole('alert')).toBeVisible();
  await expect(alerts).toHaveText(
    'この TODO の会話が進んでいるあいだは消せません。終わってから、または止めてから消してください。'
  );
  await capture(page, info, 'narrow-deletion-failure');
});

test('進捗 lays out the month, keeps its page in the address, and opens a day’s records', async ({
  page,
}, info) => {
  await openHome(page);
  const sidebar = sidebarOf(page);
  await sidebar.getByRole('button', { name: '見積もり', exact: true }).click();
  await sidebar.getByRole('button', { name: '進捗' }).click();
  await expect(page).toHaveURL(/#\/history\?project=project:estimate&view=progress$/);
  await expect(sidebar.getByRole('button', { name: '進捗' })).toHaveAttribute(
    'aria-current',
    'true'
  );
  // The progress is of the project in view, which stays marked.
  await expect(sidebar.getByRole('button', { name: '見積もり', exact: true })).toHaveAttribute(
    'aria-current',
    'true'
  );
  const heading = page.getByRole('heading', { level: 1, name: '進捗' });
  await expect(heading).toBeVisible();
  await expect(page.locator('.todo-screen__range')).toHaveText('2026年11月');
  await expect(page.getByRole('button', { name: '今月へ' })).toHaveCount(0);
  await expect(page.getByRole('button', { name: '月', exact: true })).toHaveAttribute(
    'aria-pressed',
    'true'
  );

  const goal = page.getByRole('region', { name: '見積もりの目標' });
  await expect(goal).toContainText('受注 10 件');
  await expect(goal).toContainText('12/25 まで');
  await expect(goal).toContainText('40%');
  await expect(goal).toContainText('このペースなら 2026 年 12 月のなかばに届きます。');
  await expect(page.locator('.todo-progress__lead')).toHaveText(
    '今週は、見積もりが 1 件進みました。完了した TODO は 1 件です。受注 10 件の目標に対して、いまは 40% です。このペースなら 2026 年 12 月のなかばに届きます。'
  );
  // A day ahead opens nothing.
  await expect(page.getByRole('button', { name: /^11月5日/ })).toHaveCount(0);
  expect(await hasNoSideScroll(page)).toBe(true);
  await capture(page, info, 'progress-month');

  // A day opens beside the calendar, in the conversation's place, and the sidebar folds away.
  await page.getByRole('button', { name: '11月3日（火）、実績 1 件、完了した TODO 1 件' }).click();
  await expect(page).toHaveURL(/view=progress&day=2026-11-03$/);
  const day = page.getByRole('region', { name: '11月3日（火）' });
  await expect(day).toContainText('丸和商事から受注');
  await expect(day).toContainText('名刺 40 枚を入れておく');
  await expect(sidebarOf(page)).toHaveCount(0);
  expect(await hasNoSideScroll(page)).toBe(true);
  await capture(page, info, 'progress-day');

  // The record's conversation is its TODO's, so it opens as that TODO's; the address is
  // replaced, so back returns to the day.
  await day.getByRole('button', { name: 'この実績の会話を開く: 丸和商事から受注' }).click();
  await expect(page).toHaveURL(/#\/history\?todo=t-resubmit$/);
  await expect(page.getByRole('region', { name: '見積書を再提出する' })).toBeVisible();
  await page.goBack();
  await expect(page).toHaveURL(/view=progress&day=2026-11-03$/);
  await expect(day).toBeVisible();
  await page.getByRole('button', { name: 'この日を閉じる' }).click();
  await expect(day).toHaveCount(0);
  await expect(heading).toBeFocused();
  await expect(sidebar).toBeVisible();

  // The month is the address's: a reload keeps it, and 今月へ returns to today's.
  await page.getByRole('button', { name: '前の月' }).click();
  await expect(page).toHaveURL(/view=progress&on=2026-10-01$/);
  await expect(page.locator('.todo-progress__lead')).toContainText(
    '10月は、見積もりが 3 件進みました。'
  );
  await page.reload();
  await expect(page.locator('.todo-screen__range')).toHaveText('2026年10月');
  await page.getByRole('button', { name: '今月へ' }).click();
  await expect(page).toHaveURL(/#\/history\?project=project:estimate&view=progress$/);
  await expect(heading).toBeFocused();

  // The year lays out its months, and a month opens as its calendar.
  await page.getByRole('button', { name: '年', exact: true }).click();
  await expect(page).toHaveURL(/view=progress&span=year$/);
  await expect(page.locator('.todo-screen__range')).toHaveText('2026年');
  const months = page.getByRole('group', { name: '2026年' }).getByRole('button');
  await expect(months).toHaveCount(12);
  await capture(page, info, 'progress-year');
  await page.getByRole('button', { name: '2026年10月、実績 2 件、完了した TODO 0 件' }).click();
  await expect(page).toHaveURL(/view=progress&on=2026-10-01$/);
  await expect(page.locator('.todo-screen__range')).toHaveText('2026年10月');

  // Every organization's progress, with each goal there is.
  await sidebar.getByRole('button', { name: 'すべての TODO' }).click();
  await sidebar.getByRole('button', { name: '進捗' }).click();
  await expect(page).toHaveURL(/#\/history\?view=progress$/);
  await expect(page.locator('.todo-progress__lead')).toContainText(
    '今週は、プロダクトが 1 本、見積もりが 1 件進みました。完了した TODO は 2 件です。'
  );
  await capture(page, info, 'progress-all');
});

test('a project’s goal is set from its menu or from its progress, opening on the goal it has', async ({
  page,
}, info) => {
  await openHome(page);
  const sidebar = sidebarOf(page);
  const menu = (name: string) => sidebar.getByRole('button', { name: `${name} のメニュー` });

  // A project with a goal opens on it.
  await menu('見積もり').click();
  await page.getByRole('menuitem', { name: '目標を設定' }).click();
  const editing = page.getByRole('dialog', { name: '見積もりの目標を直す' });
  await expect(editing.getByLabel('目標', { exact: true })).toHaveValue('受注');
  await expect(editing.getByLabel('量')).toHaveValue('10');
  await expect(editing.getByLabel('期限')).toHaveValue('2026-12-25');
  await capture(page, info, 'goal-form-edit');
  await editing.getByRole('button', { name: 'キャンセル' }).click();
  await expect(editing).toHaveCount(0);
  await expect(menu('見積もり')).toBeFocused();

  // One without a goal opens empty, and the goal saved is the one it opens on next.
  await menu('採用').click();
  await page.getByRole('menuitem', { name: '目標を設定' }).click();
  const setting = page.getByRole('dialog', { name: '採用の目標を決める' });
  await expect(setting.getByLabel('目標', { exact: true })).toHaveValue('');
  await setting.getByLabel('目標', { exact: true }).fill('採用');
  await setting.getByLabel('量').fill('3');
  await setting.getByLabel('単位').fill('人');
  await setting.getByLabel('期限').fill('2027-03-31');
  await capture(page, info, 'goal-form-set');
  await setting.getByRole('button', { name: '保存' }).click();
  await expect(setting).toHaveCount(0);
  await expect(menu('採用')).toBeFocused();
  await menu('採用').click();
  await page.getByRole('menuitem', { name: '目標を設定' }).click();
  const saved = page.getByRole('dialog', { name: '採用の目標を直す' });
  await expect(saved.getByLabel('単位')).toHaveValue('人');
  await saved.getByRole('button', { name: '目標を外す' }).click();
  await expect(saved).toHaveCount(0);

  // The progress of a project without a goal offers to set one.
  await sidebar.getByRole('button', { name: '採用', exact: true }).click();
  await sidebar.getByRole('button', { name: '進捗' }).click();
  const goal = page.getByRole('region', { name: '採用の目標' });
  await expect(goal).toContainText('まだ目標がありません。');
  await goal.getByRole('button', { name: '目標を設定' }).click();
  const fromProgress = page.getByRole('dialog', { name: '採用の目標を決める' });
  await fromProgress.getByLabel('目標', { exact: true }).fill('面接');
  await fromProgress.getByLabel('量').fill('5');
  await fromProgress.getByLabel('単位').fill('回');
  await fromProgress.getByLabel('期限').fill('2026-12-25');
  await fromProgress.getByRole('button', { name: '保存' }).click();
  await expect(fromProgress).toHaveCount(0);
  // Its 「目標を設定」 is gone with the goal set, so focus goes to the page's heading.
  await expect(goal).toContainText('面接 5 回');
  await expect(goal).toContainText('12/25 まで');
  await expect(goal).toContainText('まだ実績がありません。');
  await expect(page.getByRole('heading', { level: 1, name: '進捗' })).toBeFocused();
});

test('a TODO’s conversation takes the list’s place and closes to the list as it was left', async ({
  page,
}, info) => {
  await openHome(page);
  const list = page.getByRole('region', { name: 'すべての TODO' });
  // The list as the user leaves it: scrolled, and a line half written.
  await page.setViewportSize({ width: 1360, height: 420 });
  const newLine = page.getByRole('textbox', { name: 'その他に TODO を追加' });
  await newLine.fill('書きかけ');
  const scroll = page.locator('.todo-screen__scroll');
  await scroll.evaluate((element) => element.scrollTo(0, element.scrollHeight));
  const scrolled = await scroll.evaluate((element) => element.scrollTop);
  expect(scrolled).toBeGreaterThan(0);

  // From the keyboard, the row opens its conversation, which takes the focus the list held.
  await page.getByRole('button', { name: /^リリースノートの下書きを書く/ }).focus();
  await page.keyboard.press('Enter');
  const pane = page.getByRole('region', { name: 'リリースノートの下書きを書く' });
  await expect(pane).toBeVisible();
  await expect(list).toBeHidden();
  await expect(page.locator('.todo-screen__conversation')).toBeFocused();
  await page.setViewportSize({ width: 1360, height: 900 });
  await page.evaluate(
    (detail) => window.dispatchEvent(new CustomEvent('test:conversation', { detail })),
    actionFromSuggestion('action-notes')
  );
  await expect(pane.getByText('10 月分の変更点を下書きにまとめました。')).toBeVisible();
  // Across the screen, with the sidebar as the user left it.
  const screenBox = (await page.locator('.todo-screen').boundingBox())!;
  const paneBox = (await page.locator('.todo-screen__conversation').boundingBox())!;
  expect(paneBox.width).toBe(screenBox.width);
  await expect(sidebarOf(page)).toBeVisible();
  expect(await hasNoSideScroll(page)).toBe(true);
  await capture(page, info, 'conversation-centered');

  // Hidden, the sidebar leaves the conversation's header clear of its toggle.
  await page.keyboard.press('Meta+B');
  await expect(sidebarOf(page)).toHaveCount(0);
  const toggle = (await page.getByRole('button', { name: 'サイドバーを表示' }).boundingBox())!;
  const header = (await pane.locator('header').first().boundingBox())!;
  expect(header.x).toBeGreaterThanOrEqual(toggle.x + toggle.width);
  await page.keyboard.press('Meta+B');
  await expect(sidebarOf(page)).toBeVisible();

  await page.setViewportSize({ width: 1360, height: 420 });
  await pane.getByRole('button', { name: '会話を閉じる' }).click();
  await expect(page).toHaveURL(/#\/history$/);
  await expect(list).toBeFocused();
  await expect(newLine).toHaveValue('書きかけ');
  expect(await scroll.evaluate((element) => element.scrollTop)).toBe(scrolled);
});

test('a file open beside a TODO’s conversation folds the sidebar until it closes', async ({
  page,
}, info) => {
  await openHome(page, '', {
    ...SUGGESTION,
    suggestionText: Array.from(
      { length: 24 },
      (_, index) => `確認事項 ${index + 1}。 ${SUGGESTION.suggestionText.repeat(2)}`
    ).join('\n\n'),
    artifacts: ['/Users/me/Documents/質問リスト.md'],
  });
  await page.getByRole('button', { name: /^来週の面接の質問リストを作る/ }).click();
  const pane = page.getByRole('region', { name: '来週の面接の質問リストを作る' });
  const chip = pane.getByRole('button', { name: 'MD 質問リスト.md' });
  await expect(sidebarOf(page)).toBeVisible();
  await chip.click();
  await expect(page.locator('.suggestion-task--split')).toBeVisible();
  await expect(chip).toBeInViewport({ ratio: 1 });
  await expect(sidebarOf(page)).toHaveCount(0);
  expect(await hasNoSideScroll(page)).toBe(true);
  await capture(page, info, 'conversation-file');

  // The toggle shows it beside the file; the file closed, it is as the user left it.
  await page.getByRole('button', { name: 'サイドバーを表示' }).click();
  await expect(sidebarOf(page)).toBeVisible();
  await chip.click();
  await expect(page.locator('.suggestion-task--split')).toHaveCount(0);
  await expect(sidebarOf(page)).toBeVisible();
  await capture(page, info, 'conversation-file-closed');

  // Closing the conversation with the file open leaves the sidebar as the user left it too.
  await chip.click();
  await expect(sidebarOf(page)).toHaveCount(0);
  await pane.getByRole('button', { name: '会話を閉じる' }).click();
  await expect(sidebarOf(page)).toBeVisible();
});

test('the rail’s ＋ adds an organization with its image shrunk to a small icon, and shows it', async ({
  page,
}, info) => {
  await openHome(page);
  const rail = railOf(page);
  await page.getByRole('button', { name: '組織を追加' }).click();
  const dialog = page.getByRole('dialog', { name: '組織を追加' });
  await expect(dialog.getByRole('textbox', { name: '組織の名前' })).toBeFocused();
  await dialog.getByRole('textbox', { name: '組織の名前' }).fill('Labs');
  // A 400×300 photo-like PNG, drawn by the browser.
  const picked = await page.evaluate(() => {
    const canvas = document.createElement('canvas');
    canvas.width = 400;
    canvas.height = 300;
    const context = canvas.getContext('2d')!;
    for (let x = 0; x < 400; x += 4)
      for (let y = 0; y < 300; y += 4) {
        context.fillStyle = `rgb(${(x * 7) % 256}, ${(y * 5) % 256}, ${(x * y) % 256})`;
        context.fillRect(x, y, 4, 4);
      }
    return canvas.toDataURL('image/png').split(',')[1];
  });
  await dialog.locator('input[type="file"]').setInputFiles({
    name: 'logo.png',
    mimeType: 'image/png',
    buffer: Buffer.from(picked, 'base64'),
  });
  await expect(dialog.getByRole('button', { name: '画像を選ぶ' }).locator('img')).toBeVisible();
  await capture(page, info, 'organization-add');

  await dialog.getByRole('button', { name: '追加' }).click();
  await expect(page).toHaveURL(/#\/history\?scope=organization:labs$/);
  await expect(page.getByRole('button', { name: '組織を追加' })).toBeFocused();
  const labs = rail.getByRole('button', { name: 'Labs' });
  await expect(labs).toHaveAttribute('aria-pressed', 'true');
  // What was sent: a 128px square WebP within the backend's 64 KiB.
  const icon = await labs.locator('img').evaluate(async (image: HTMLImageElement) => {
    await image.decode();
    const base64 = image.src.split(',')[1];
    return {
      type: image.src.slice(0, image.src.indexOf(';')),
      width: image.naturalWidth,
      height: image.naturalHeight,
      bytes: atob(base64).length,
    };
  });
  expect(icon).toMatchObject({ type: 'data:image/webp', width: 128, height: 128 });
  expect(icon.bytes).toBeLessThanOrEqual(64 * 1024);
  await expect(sidebarOf(page).getByRole('heading', { level: 2, name: 'Labs' })).toBeVisible();
  await capture(page, info, 'organization-rail');

  // A project in view; its row has no folders under it.
  await rail.getByRole('button', { name: 'Xer' }).click();
  await sidebarOf(page).getByRole('button', { name: '見積もり', exact: true }).click();
  await expect(page.locator('.history-project__details')).toHaveCount(0);
  await capture(page, info, 'organization-project');
});

const importStarts = (page: Page) =>
  page.evaluate(
    () => (window as unknown as { importStarts: TodoImportStartRequest[] }).importStarts
  );

// Hidden with the list while a draft is open, they still mark it.
const openImportRows = (page: Page) =>
  page
    .getByRole('list', { name: '途中の取り込み', includeHidden: true })
    .getByRole('button', { includeHidden: true });

/** Opens the area under the list where text and files are imported, and returns its field. */
async function openImportField(page: Page) {
  await page.getByRole('button', { name: 'TODO をインポート' }).click();
  const field = page.getByRole('textbox', { name: 'ファイルやテキストから取り込む' });
  await expect(field).toBeFocused();
  return field;
}

test('lines pasted into the bar open a draft in the list’s place, which registers what it names', async ({
  page,
}, info) => {
  await openHome(page);
  await capture(page, info, 'import-closed');
  const field = await openImportField(page);
  await field.fill('見積書を再提出する\n値引きの条件をまとめる');
  await capture(page, info, 'import-bar');
  await field.press('Enter');

  const pane = page.locator('.todo-screen__import');
  await expect(pane.getByRole('heading', { level: 1, name: 'TODO の取り込み' })).toBeVisible();
  await expect(pane).toBeFocused();
  await expect(page.getByRole('region', { name: 'すべての TODO' })).toBeHidden();
  await expect(sidebarOf(page)).toBeVisible();
  await expect(page).toHaveURL(/[?&]import=[0-9a-f-]{36}/);
  expect(await importStarts(page)).toEqual([
    {
      import_id: expect.any(String),
      scope: 'all',
      text: '見積書を再提出する\n値引きの条件をまとめる',
    },
  ]);
  // A started import closes the area.
  await expect(field).toHaveCount(0);

  // A new organization and project are marked; the open TODO the draft repeats is left out.
  await expect(pane.getByRole('heading', { name: '取引先 B 新規' })).toBeVisible();
  await expect(pane.getByRole('heading', { name: 'サイト改修 新規' })).toBeVisible();
  await expect(pane.getByRole('heading', { name: 'Xer', exact: true })).toBeVisible();
  await expect(pane.getByText('すでにある')).toBeVisible();
  await expect(pane.getByRole('button', { name: /^開始日未定、期限なし: / }).first()).toHaveText(
    '未定 →'
  );
  await expect(pane.getByRole('button', { name: '3 件を登録' })).toBeEnabled();
  await capture(page, info, 'import-draft');

  // Edits write the whole draft and show what the backend made of it.
  await pane.getByRole('checkbox', { name: 'それでも登録' }).check();
  await expect(pane.getByRole('button', { name: '4 件を登録' })).toBeEnabled();
  await pane.getByRole('button', { name: '下書きから外す: 問い合わせフォームを直す' }).click();
  await expect(pane.getByRole('button', { name: '3 件を登録' })).toBeEnabled();
  const text = pane.getByRole('textbox', { name: 'TODO' }).first();
  await text.fill('トップページの見出しを直す');
  await text.press('Enter');
  await expect(pane.getByRole('textbox', { name: 'TODO' }).first()).toHaveValue(
    'トップページの見出しを直す'
  );

  // A narrow window keeps it on screen.
  await page.setViewportSize({ width: 900, height: 820 });
  expect(await hasNoSideScroll(page)).toBe(true);
  await capture(page, info, 'import-narrow');
  await page.setViewportSize({ width: 1360, height: 900 });

  await pane.getByRole('button', { name: '3 件を登録' }).click();
  await expect(pane).toHaveCount(0);
  await expect(page).not.toHaveURL(/import=/);
  await expect(openImportRows(page)).toHaveCount(0);
  await expect(page.getByText('3 件の TODO を登録しました。')).toHaveRole('status');
  await expect(page.getByRole('region', { name: 'すべての TODO' })).toBeFocused();
  // The new organization's project is read with the workspace, and names its TODO's place.
  await expect(chipsOf(rowOf(allList(page), 'トップページの見出しを直す'))).toHaveText([
    '取引先 B › サイト改修',
  ]);
  await expect(rowOf(allList(page), '見積書を再提出する')).toHaveCount(2);
});

test('a file attached in an organization drafts inside it, and やめる closes the draft', async ({
  page,
}, info) => {
  await openHome(page, '?scope=organization:xer');
  // The list takes a drop once its import is ready; a drop before then would find no listener.
  await expect(page.getByRole('button', { name: 'TODO をインポート' })).toBeEnabled();
  // A file dropped on the list while the import is closed opens it, with the file attached.
  const dropped = await page.evaluateHandle(() => {
    const data = new DataTransfer();
    data.items.add(new File(['# 議事録'], 'notes.md', { type: 'text/markdown' }));
    return data;
  });
  await page.locator('.todo-screen__list').dispatchEvent('drop', { dataTransfer: dropped });
  await expect(page.locator('.todo-import-bar').getByText('notes.md')).toBeVisible();
  await expect(page.getByRole('textbox', { name: 'ファイルやテキストから取り込む' })).toBeFocused();
  await capture(page, info, 'import-bar-attached');

  await page.getByRole('button', { name: '下書きを作る' }).click();
  const pane = page.locator('.todo-screen__import');
  await expect(pane.getByRole('heading', { name: '見積もり', exact: true })).toBeVisible();
  // Inside one organization the draft names no organization.
  await expect(pane.getByRole('heading', { name: 'Xer' })).toHaveCount(0);
  expect((await importStarts(page)).at(-1)).toEqual({
    import_id: expect.any(String),
    scope: 'organization',
    organization_id: 'xer',
    files: [
      { attachment_id: '6f1c7a64-5d1e-4c4b-9b5b-3d0d7c3f2a10', name: 'notes.md', byte_size: 11 },
    ],
  });
  // A started import closes the area back to its button, hidden with the list.
  await expect(page.locator('.todo-import-bar')).toHaveCount(0);
  await expect(
    page.getByRole('button', { name: 'TODO をインポート', includeHidden: true })
  ).toHaveAttribute('aria-expanded', 'false');
  // Sent with no text, the draft in progress is named by its file.
  await expect(openImportRows(page)).toHaveCount(1);
  await expect(openImportRows(page).filter({ hasText: 'notes.md' })).toHaveAttribute(
    'aria-current',
    'true'
  );

  await pane.getByRole('button', { name: 'やめる' }).click();
  await expect(pane).toHaveCount(0);
  await expect(openImportRows(page)).toHaveCount(0);
  await expect(page.getByRole('region', { name: 'すべての TODO' })).toBeFocused();
});

test('a draft left for another organization is listed over its TODOs, and reopens in their place', async ({
  page,
}, info) => {
  await openHome(page);
  const field = await openImportField(page);
  await field.fill('見積書を再提出する\n値引きの条件をまとめる');
  await field.press('Enter');
  const pane = page.locator('.todo-screen__import');
  await expect(pane.getByRole('heading', { level: 1, name: 'TODO の取り込み' })).toBeVisible();
  const row = page.getByRole('button', {
    name: '下書きを開く: 見積書を再提出する',
    includeHidden: true,
  });
  await expect(row).toHaveAttribute('aria-current', 'true');

  // Another organization leaves the draft, and lists only the imports started in it.
  await railOf(page).getByRole('button', { name: 'Xer' }).click();
  await expect(page).toHaveURL(/#\/history\?scope=organization:xer$/);
  await expect(pane).toHaveCount(0);
  await expect(openImportRows(page)).toHaveCount(0);

  await railOf(page).getByRole('button', { name: 'すべての組織' }).click();
  await expect(page).toHaveURL(/#\/history$/);
  await expect(row).toBeVisible();
  await expect(row).not.toHaveAttribute('aria-current');
  await expect(row).toContainText('下書き中');
  await capture(page, info, 'open-import-row');

  await row.click();
  await expect(page).toHaveURL(/[?&]import=[0-9a-f-]{36}/);
  await expect(pane.getByRole('heading', { name: 'Xer', exact: true })).toBeVisible();
  await expect(row).toHaveAttribute('aria-current', 'true');
  await capture(page, info, 'open-import-reopened');
});

test('an organization with no project yet adds a TODO in no project, and takes an import', async ({
  page,
}) => {
  await openHome(page);
  await page.getByRole('button', { name: '組織を追加' }).click();
  const dialog = page.getByRole('dialog', { name: '組織を追加' });
  await dialog.getByRole('textbox', { name: '組織の名前' }).fill('Labs');
  await dialog.getByRole('button', { name: '追加' }).click();
  await expect(page).toHaveURL(/scope=organization:labs/);

  // Its empty list is written into at its one place, its own no project, which the line names.
  await expect(page.getByText('TODO はまだありません。')).toHaveCount(0);
  await expect(groups(page).locator('.todo-group__head')).toHaveText([/^その他$/]);
  await expect(page.getByRole('textbox', { name: /に TODO を追加$/ })).toHaveCount(1);
  const field = page.getByRole('textbox', { name: 'その他に TODO を追加' });
  await field.fill('見積書を送る');
  await field.press('Enter');
  await expect(field).toHaveValue('');
  // The line stays where it was, now above its first TODO, and keeps the focus.
  await expect(field).toBeFocused();
  await expect(groups(page).locator('.todo-group__head')).toHaveText([/^その他0 \/ 1$/]);
  const importField = await openImportField(page);
  await importField.fill('見積書を送る\n請求書を作る');
  await importField.press('Enter');
  await expect(page.locator('.todo-screen__import')).toBeVisible();
  expect((await importStarts(page)).at(-1)).toEqual({
    import_id: expect.any(String),
    scope: 'organization',
    organization_id: 'labs',
    text: '見積書を送る\n請求書を作る',
  });
});

test('an organization’s list keeps every place while it is written on, and adds projects from its last button', async ({
  page,
}) => {
  await openHome(page, '?scope=organization:xer');
  const hiring = page.getByRole('region', { name: '採用' });
  const other = page.getByRole('region', { name: 'その他' });
  const hiringLine = hiring.getByRole('textbox', { name: '採用に TODO を追加' });
  await hiringLine.fill('面接官を決める');

  // その他 takes its first TODO, then 採用 loses its last: neither line goes, nor what it holds.
  const otherLine = other.getByRole('textbox', { name: 'その他に TODO を追加' });
  await otherLine.fill('請求書の宛名を確かめる');
  await otherLine.press('Enter');
  await expect(rowOf(other, '請求書の宛名を確かめる')).toBeVisible();
  await expect(otherLine).toBeFocused();
  await hiring.getByRole('button', { name: '削除: 来週の面接の質問リストを作る' }).click();
  await expect(hiring.locator('.todo-group__head')).toHaveText(/^採用$/);
  await expect(hiringLine).toHaveValue('面接官を決める');

  // A new project is made in the organization, as the sidebar's ＋ makes it, above その他.
  await projectAddButton(page).click();
  const dialog = page.getByRole('dialog', { name: 'プロジェクトを作成' });
  await dialog.getByRole('textbox', { name: 'プロジェクト名' }).fill('販路開拓');
  await dialog.getByRole('button', { name: '作成' }).click();
  await expect(dialog).toHaveCount(0);
  await expect(projectAddButton(page)).toBeFocused();
  await expect(groups(page).locator('h3')).toHaveText(['見積もり', '採用', '販路開拓', 'その他']);
  await expect(
    sidebarOf(page).getByRole('button', { name: '販路開拓', exact: true })
  ).toBeVisible();

  // Across all organizations the TODOs are one list with no places of their own, and no project
  // is named there.
  await railOf(page).getByRole('button', { name: 'すべての組織' }).click();
  await expect(page.getByRole('region', { name: 'すべての TODO' })).toBeVisible();
  await expect(groups(page)).toHaveCount(0);
  await expect(projectAddButton(page)).toHaveCount(0);
});

test('the dialog that adds a project takes its folders and goal, and says what failed once it exists', async ({
  page,
}, info) => {
  await openHome(page, '?scope=organization:xer');
  await projectAddButton(page).click();
  const dialog = page.getByRole('dialog', { name: 'プロジェクトを作成' });
  const name = dialog.getByRole('textbox', { name: 'プロジェクト名' });
  await expect(name).toBeFocused();
  await expect(dialog.getByText('フォルダはまだありません。')).toBeVisible();
  await capture(page, info, 'project-dialog-empty');

  // Nothing is made without a name, nor with a goal half written.
  await dialog.getByRole('button', { name: '作成' }).click();
  await expect(dialog.getByText('プロジェクト名を入力してください。')).toBeVisible();
  await name.fill('新製品');
  await dialog.getByLabel('単位').fill('件');
  await dialog.getByRole('button', { name: '作成' }).click();
  await expect(dialog.getByText('量は 0 より大きい数で書いてください。')).toBeVisible();
  await capture(page, info, 'project-dialog-invalid');

  // A taken name is told in the dialog, which stays.
  await name.fill('採用');
  await dialog.getByLabel('単位').fill('');
  await dialog.getByLabel('目標').fill('発売する');
  await dialog.getByRole('button', { name: '作成' }).click();
  await expect(dialog.getByRole('alert')).toHaveText(
    '採用 という名前のプロジェクトがすでにあります。'
  );

  await name.fill('新製品');
  for (const path of ['/Users/me/Developer/launch', '/Users/me/Developer/unreadable'])
    await page.evaluate((picked) => {
      (window as unknown as { folderPicks: string[] }).folderPicks.push(picked);
    }, path);
  for (let picks = 0; picks < 2; picks += 1)
    await dialog.getByRole('button', { name: 'フォルダを追加' }).click();
  await expect(dialog.getByRole('listitem')).toHaveCount(2);
  await dialog.getByLabel('量').fill('10');
  await dialog.getByLabel('単位').fill('件');
  await capture(page, info, 'project-dialog-filled');
  await page.setViewportSize({ width: 520, height: 640 });
  await capture(page, info, 'project-dialog-narrow');
  await page.setViewportSize({ width: 1360, height: 900 });

  // One folder was refused after the project was made: the project stays, with its goal.
  await dialog.getByRole('button', { name: '作成' }).click();
  // The dialog is named by what it now says.
  const created = page.getByRole('dialog', { name: '新製品 を作成しました。' });
  await expect(created.getByRole('alert')).toContainText('/Users/me/Developer/unreadable');
  await expect(created.getByRole('button', { name: '閉じる' })).toBeFocused();
  await expect(sidebarOf(page).getByRole('alert')).toHaveCount(0);
  await capture(page, info, 'project-dialog-failed');
  await created.getByRole('button', { name: '閉じる' }).click();
  await expect(created).toHaveCount(0);

  await expect(sidebarOf(page).getByRole('button', { name: '新製品', exact: true })).toBeVisible();
  await sidebarOf(page).getByRole('button', { name: '新製品 のメニュー' }).click();
  await page.getByRole('menuitem', { name: '目標を設定' }).click();
  await expect(page.getByRole('dialog').getByLabel('目標')).toHaveValue('発売する');
});

// Catches a TODO's conversation opened by its address, as a schedule in Settings opens it, showing
// nothing while the TODO is not in the list, as one done over a week ago is not.
test('a conversation whose TODO the list does not hold opens by itself', async ({ page }) => {
  await openHome(page, '?item=action:action-closed');
  await expect(page.getByText('会話を読み込んでいます')).toBeVisible();
  await page.evaluate(
    (detail) => window.dispatchEvent(new CustomEvent('test:conversation', { detail })),
    actionFromSuggestion('action-closed')
  );
  await expect(page.getByText('10 月分の変更点を下書きにまとめました。')).toBeVisible();
  await expect(page.getByRole('region', { name: 'すべての TODO' })).toBeHidden();
});

// Catches a TODO whose conversation is still its suggestion hiding the schedule set up with it, so
// that it cannot be switched off where the user reads the suggestion, or seen with the others.
test('a TODO’s suggestion shows its schedule under its text and in the header, switched there', async ({
  page,
}, info) => {
  await page.addInitScript(() => {
    (window as unknown as { schedules: object[] }).schedules = [
      {
        hook_id: 'task.questions',
        at: null,
        every: 'week',
        offset: '9h',
        on: null,
        match: [],
        until: null,
        message: '面接の質問リストを見直して、足りない観点を書き出してください。',
        enabled: true,
        next_fire_at: '2026-11-09T00:00:00Z',
        created_from_action_id: null,
        created_from_title: '来週の面接の質問リストを作る',
        todo_id: 't-questions',
        target_action_id: null,
        title: null,
        organization_id: null,
        project_id: null,
        last_result: null,
        failure_count: 0,
        stopped_reason: null,
      },
    ];
  });
  await openHome(page, '?todo=t-questions');
  const pane = page.getByRole('region', { name: '来週の面接の質問リストを作る' });
  const cards = pane.getByRole('list', { name: 'この会話の予定' });
  await expect(cards).toHaveText(/^毎週月曜 9:00/);
  // Under the suggestion's text and before its rating, which closes the suggestion; nothing sits
  // on the reply field.
  const text = pane.getByText('来週の面接に向けて', { exact: false });
  const rating = pane.getByRole('button', { name: '良い' });
  expect((await cards.boundingBox())!.y).toBeGreaterThan((await text.boundingBox())!.y);
  expect((await rating.boundingBox())!.y).toBeGreaterThan((await cards.boundingBox())!.y);
  // What it sends shows under its time, with nothing to open.
  const message = cards.locator('.conversation-schedule__message');
  await expect(message).toBeVisible();
  await expect(message).toHaveText(
    '面接の質問リストを見直して、足りない観点を書き出してください。'
  );
  await expect(cards.getByText('送る内容')).toHaveCount(0);
  const toggle = cards.getByRole('switch');
  await expect(toggle).toBeChecked();
  await capture(page, info, 'suggestion-card-on');

  await toggle.click();
  await expect(toggle).not.toBeChecked();
  await capture(page, info, 'suggestion-card-off');

  // The header opens every schedule of the conversation, with what each sends.
  await pane.getByRole('button', { name: 'この会話の予定 1' }).click();
  const all = page.getByRole('dialog', { name: 'この会話の予定' });
  await expect(all).toContainText('毎週月曜 9:00、この会話を続けます。');
  await expect(all.getByRole('switch')).not.toBeChecked();
  // The popover hangs from the header, a window drag region: without no-drag the app's window
  // takes a click on 送る内容 as a drag, which a page click here cannot show.
  await expect(all).toHaveCSS('-webkit-app-region', 'no-drag');
  const folded = all.locator('details p');
  await expect(folded).toBeHidden();
  await all.getByText('送る内容').click();
  await expect(folded).toBeVisible();
  await capture(page, info, 'suggestion-header-schedules');
  await all.getByRole('switch').click();
  await expect(toggle).toBeChecked();
  await page.keyboard.press('Escape');
  await expect(all).toBeHidden();
});

type ActionConversationEntry = ActionConversationPage['runs'][number]['entries'][number];

/**
 * The schedules of リリースノートの下書きを書く's conversation: one asked for in it, and one its
 * suggestion set up with its TODO, which continues it.
 */
async function installNotesSchedules(page: Page) {
  await page.addInitScript(() => {
    (window as unknown as { schedules: object[] }).schedules = [
      {
        hook_id: 'task.notes',
        at: null,
        every: 'week',
        offset: '105h',
        on: null,
        match: [],
        until: null,
        message: '今週の変更点を見て、リリースノートの下書きを更新してください。',
        enabled: true,
        next_fire_at: '2026-11-06T09:00:00Z',
        created_from_action_id: 'action-notes',
        created_from_title: 'リリースノートの下書きを書く',
        todo_id: null,
        target_action_id: 'action-notes',
        title: null,
        organization_id: null,
        project_id: null,
        last_result: null,
        failure_count: 0,
        stopped_reason: null,
      },
    ];
  });
  await page.addInitScript(() => {
    const target = window as unknown as { schedules: Record<string, unknown>[] };
    // The one the suggestion set up with its TODO, which continues this conversation.
    target.schedules.push({
      ...target.schedules[0],
      hook_id: 'task.notes-todo',
      every: 'day',
      offset: '8h',
      message: '前日の変更点を確かめて、下書きに足してください。',
      created_from_action_id: null,
      todo_id: 't-notes',
    });
  });
}

/** Shows action-notes with these entries after its first message, and its suggestion or none. */
async function showNotesConversation(
  page: Page,
  entries: ActionConversationEntry[],
  suggestion: 'approved' | 'none' = 'approved'
) {
  const update = actionFromSuggestion('action-notes');
  if (update.kind !== 'action_updated') throw new Error('expected an Action update');
  const { page: conversation } = update.snapshot;
  if (suggestion === 'none') {
    conversation.action = {
      ...conversation.action,
      suggestion_id: null,
      approved_suggestion: null,
    };
    conversation.runs[0].entries = conversation.runs[0].entries.map((entry) =>
      entry.step_kind === 'user'
        ? {
            ...entry,
            approved_suggestion: null,
            content: '前日の変更点を確かめて、下書きに足してください。',
          }
        : entry
    );
  }
  // A page lists its entries newest first.
  conversation.runs[0].entries.unshift(...[...entries].reverse());
  await page.evaluate(
    (detail) => window.dispatchEvent(new CustomEvent('test:conversation', { detail })),
    update
  );
}

const savedSchedule = (step: number, hookId: string): ActionConversationEntry => ({
  step_kind: 'tool',
  step_id: `step-${step}`,
  step_number: step,
  label: 'create_hook',
  status: 'success',
  outcome: 'completed',
  subject: null,
  output_preview: null,
  output_available: true,
  images: [],
  file_edit: null,
  network_hosts: [],
  hook_id: hookId,
});

/** The user's second message, at timeline step `step`. */
const userReply = (step: number, content: string): ActionConversationEntry => ({
  step_kind: 'user',
  chat_note: null,
  approved_suggestion: null,
  step_id: `step-${step}`,
  step_number: step,
  content,
  message_id: `message-${step}`,
  accepted_sequence: 2,
  images: [],
  project_refs: [],
  status: 'adopted',
});

// Catches a schedule the user said yes to in a conversation hidden in the folded work that set it,
// or missing from the header's list of the conversation's schedules.
test('a schedule set in a conversation shows after the work that set it, and in the header', async ({
  page,
}, info) => {
  await installNotesSchedules(page);
  await openHome(page, '?todo=t-notes');
  const pane = page.getByRole('region', { name: 'リリースノートの下書きを書く' });
  await expect(pane).toBeVisible();
  await showNotesConversation(page, [savedSchedule(2, 'task.notes')]);
  const [underSuggestion, underWork] = [0, 1].map((index) =>
    pane.getByRole('list', { name: 'この会話の予定' }).nth(index)
  );
  await expect(underSuggestion).toHaveText(/^毎日 8:00/);
  const rating = pane.getByRole('button', { name: '良い' });
  expect((await rating.boundingBox())!.y).toBeGreaterThan((await underSuggestion.boundingBox())!.y);
  await expect(underWork).toHaveText(/^毎週金曜 9:00/);
  await expect(pane.getByRole('button', { name: /^Pantarayの作業/ })).toHaveAttribute(
    'aria-expanded',
    'false'
  );
  await capture(page, info, 'action-card');

  await pane.getByRole('button', { name: 'この会話の予定 2' }).click();
  const all = page.getByRole('dialog', { name: 'この会話の予定' });
  await expect(all).toContainText('毎週金曜 9:00、この会話を続けます。');
  await expect(all).toContainText('毎日 8:00、この会話を続けます。');
  await capture(page, info, 'action-header-schedules');
});

// Catches a schedule shown twice once a later step changed it, under the suggestion and after
// each work that set it, the older cards with what it no longer is.
test('a schedule changed later in the conversation shows once, after the last work that set it', async ({
  page,
}, info) => {
  await installNotesSchedules(page);
  await openHome(page, '?todo=t-notes');
  const pane = page.getByRole('region', { name: 'リリースノートの下書きを書く' });
  await expect(pane).toBeVisible();
  await showNotesConversation(page, [
    savedSchedule(2, 'task.notes'),
    userReply(3, '朝の予定は 9 時にして、金曜のも残して'),
    savedSchedule(4, 'task.notes'),
    savedSchedule(5, 'task.notes-todo'),
  ]);
  const cards = pane.getByRole('list', { name: 'この会話の予定' });
  await expect(cards).toHaveCount(1);
  await expect(cards.getByRole('listitem')).toHaveCount(2);
  const reply = pane.getByText('朝の予定は 9 時にして', { exact: false });
  expect((await cards.boundingBox())!.y).toBeGreaterThan((await reply.boundingBox())!.y);
  await capture(page, info, 'action-changed');
});

// Catches the schedules of a TODO whose conversation a schedule or a reply opened, with no
// suggestion shown above it, missing from the conversation while the header counts them.
test('a conversation a schedule opened shows its TODO’s schedules at its start', async ({
  page,
}, info) => {
  await installNotesSchedules(page);
  await openHome(page, '?todo=t-notes');
  const pane = page.getByRole('region', { name: 'リリースノートの下書きを書く' });
  await expect(pane).toBeVisible();
  await showNotesConversation(page, [], 'none');
  const cards = pane.getByRole('list', { name: 'この会話の予定' });
  await expect(cards).toHaveText(/^毎日 8:00/);
  await expect(pane.getByRole('region', { name: '提案' })).toHaveCount(0);
  await capture(page, info, 'action-opened-by-schedule');
});

// Catches two schedules at the same time whose switches read the same.
test('switches of a suggestion’s schedules at the same time are told apart', async ({
  page,
}, info) => {
  await page.addInitScript(() => {
    const base = {
      at: null,
      every: 'week',
      offset: '9h',
      on: null,
      match: [],
      until: null,
      enabled: true,
      next_fire_at: '2026-11-09T00:00:00Z',
      created_from_action_id: null,
      created_from_title: '来週の面接の質問リストを作る',
      todo_id: 't-questions',
      target_action_id: null,
      title: null,
      organization_id: null,
      project_id: null,
      last_result: null,
      failure_count: 0,
      stopped_reason: null,
    };
    (window as unknown as { schedules: object[] }).schedules = [
      { ...base, hook_id: 'task.questions', message: '面接の質問リストを見直してください。' },
      { ...base, hook_id: 'task.rooms', message: '面接の部屋の予約を確かめてください。' },
    ];
  });
  await openHome(page, '?todo=t-questions');
  const cards = page
    .getByRole('region', { name: '来週の面接の質問リストを作る' })
    .getByRole('list', { name: 'この会話の予定' });
  const switches = cards.getByRole('switch');
  await expect(switches).toHaveCount(2);
  await expect(switches.nth(0)).toHaveAccessibleDescription(
    '毎週月曜 9:00 面接の質問リストを見直してください。'
  );
  await expect(switches.nth(1)).toHaveAccessibleDescription(
    '毎週月曜 9:00 面接の部屋の予約を確かめてください。'
  );
  await capture(page, info, 'suggestion-same-time');
});

// Catches a conversation with no schedules hiding the icon, so the user never learns they can ask
// for one, or opening a popover that does not say how to.
test('a conversation with no schedules shows the icon, which says how to ask for one', async ({
  page,
}, info) => {
  await openHome(page, '?todo=t-notes');
  const pane = page.getByRole('region', { name: 'リリースノートの下書きを書く' });
  await expect(pane).toBeVisible();
  await showNotesConversation(page, []);
  const icon = pane.getByRole('button', { name: 'この会話の予定', exact: true });
  await expect(icon).toBeVisible();
  await capture(page, info, 'action-no-schedules');

  await icon.click();
  await expect(page.getByRole('dialog', { name: 'この会話の予定' })).toHaveText(
    'この会話の予定はまだありません。「毎週月曜に〜して」のように Pantaray に頼むと作れます。'
  );
  await capture(page, info, 'action-no-schedules-open');
});
