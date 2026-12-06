import type { ActionConversationPage } from './actionContracts';
import type { ActionLatestPageRead, ActionLatestPages } from './actionLatestPageReader';
import type { UserBrowserId } from '../browser/browserContract';
import type { UserBrowserWaitKind } from '../browser/userBrowserConnection';
import {
  isProcessCompletedActionEvent,
  isProcessStartedActionEvent,
  type OrchestrationServerEvent,
  type ProcessCompletedActionEvent,
  type ProcessStartedActionEvent,
  type ApprovalBlocker,
  type JsonObject,
} from '../orchestration/eventContracts';

type ConversationToolEntry = Extract<
  ActionConversationPage['runs'][number]['entries'][number],
  { step_kind: 'tool' }
>;

export type ActionTransientToolStep = {
  processId: string;
  runId: string;
  entry: ConversationToolEntry & { output_available: false };
};

export type ActionApprovalBlocker = {
  actionId: string;
  processId: string;
  approvalSessionId: string;
  toolRequestId: string;
  toolId: string;
  intentClass: string;
  commandSummary: JsonObject;
  reviewReason: string | null;
};

/** What the Action waits on the user for in one of their browsers. */
export type ActionUserBrowserWait = { browser: UserBrowserId; kind: UserBrowserWaitKind };

export type ActionLiveSnapshot = {
  actionId: string;
  page: ActionConversationPage | null;
  // Advances on each canonical read, including changes outside its first page.
  // Transient tool/approval updates retain it across IPC structured cloning.
  pageVersion: number;
  transientToolSteps: readonly ActionTransientToolStep[];
  approvalBlockers: readonly ActionApprovalBlocker[];
  // The user's browsers this Action waits on the user in, each once.
  userBrowserWaits: readonly ActionUserBrowserWait[];
  // True while the Action has a live page in the app's own hidden browser, which it can show.
  appBrowserLive: boolean;
  // A lifecycle notification is authoritative while its canonical read is pending or failed.
  lifecycle: {
    processId: string;
    status: 'processing' | ProcessCompletedActionEvent['data']['status'];
  } | null;
};

export type ActionLiveTransientEffect = { kind: 'upsert'; step: ActionTransientToolStep };
type ActionLiveApprovalEffect =
  // rootProcessId is the relay identity of the Action stream, which the snapshot
  // pins to the root process even when a blocker belongs to a subagent.
  | { kind: 'replace'; blockers: readonly ActionApprovalBlocker[]; rootProcessId: string }
  | { kind: 'clear_process'; processId: string }
  | { kind: 'clear_action' };

export type ActionLiveEventRoute = {
  belongsToActionConversation: boolean;
  legacyDisposition: 'pass' | 'suppress';
  actionId: string | null;
  refresh: boolean;
  transientEffect: ActionLiveTransientEffect | null;
  approvalEffect: ActionLiveApprovalEffect | null;
};

export type ActionLiveUpdate =
  | { kind: 'action_updated'; snapshot: ActionLiveSnapshot }
  | { kind: 'reset' };

/** How a canonical read ended: published, failed (and surfaced), or dropped by a reset. */
export type ActionLiveRefreshOutcome = 'refreshed' | 'failed' | 'superseded';

export class ActionLiveIdentityError extends Error {
  constructor(boundary: 'event' | 'page') {
    super(`Action live ${boundary} identity is inconsistent.`);
    this.name = 'ActionLiveIdentityError';
  }
}

const PASS_ROUTE: ActionLiveEventRoute = Object.freeze({
  belongsToActionConversation: false,
  legacyDisposition: 'pass',
  actionId: null,
  refresh: false,
  transientEffect: null,
  approvalEffect: null,
});

function requireMatchingEventIdentity(
  data: { action_id: string; process_id: string },
  meta: { action_id: string; process_id: string }
): void {
  if (data.action_id !== meta.action_id || data.process_id !== meta.process_id) {
    throw new ActionLiveIdentityError('event');
  }
}

function lifecycleRoute(
  event: ProcessStartedActionEvent | ProcessCompletedActionEvent,
  approvalEffect: ActionLiveApprovalEffect
): ActionLiveEventRoute {
  requireMatchingEventIdentity(event.data, event.meta);
  return {
    belongsToActionConversation: true,
    legacyDisposition: 'suppress',
    actionId: event.meta.action_id,
    refresh: true,
    transientEffect: null,
    approvalEffect,
  };
}

function normalizeApprovalBlocker(
  blocker: ApprovalBlocker,
  actionId: string
): ActionApprovalBlocker {
  const identities = [
    blocker.process_id,
    blocker.action_id,
    blocker.approval_session_id,
    blocker.tool_request_id,
    blocker.tool_id,
    blocker.intent_class,
  ];
  if (
    blocker.action_id !== actionId ||
    identities.some((value) => value.length === 0 || value !== value.trim())
  ) {
    throw new ActionLiveIdentityError('event');
  }
  return {
    actionId: blocker.action_id,
    // The blocker's own process, not the root relay identity: the approval
    // decision POST must reach the physical writer that is waiting.
    processId: blocker.process_id,
    approvalSessionId: blocker.approval_session_id,
    toolRequestId: blocker.tool_request_id,
    toolId: blocker.tool_id,
    intentClass: blocker.intent_class,
    commandSummary: blocker.command_summary,
    reviewReason: blocker.review_reason,
  };
}

export function routeActionLiveEvent(event: OrchestrationServerEvent): ActionLiveEventRoute {
  switch (event.event) {
    case 'process_started':
      return isProcessStartedActionEvent(event)
        ? lifecycleRoute(event, { kind: 'clear_process', processId: event.meta.process_id })
        : PASS_ROUTE;
    case 'process_completed':
      // Only the canonical Action completion reaches this router, and a terminal
      // Action can hold no blocker, so drop every one of them without waiting for
      // the refresh GET that may fail and strand a dead approval button.
      return isProcessCompletedActionEvent(event)
        ? lifecycleRoute(event, { kind: 'clear_action' })
        : PASS_ROUTE;
    case 'process_paused':
      requireMatchingEventIdentity(event.data, event.meta);
      return {
        belongsToActionConversation: true,
        legacyDisposition: 'suppress',
        actionId: event.meta.action_id,
        refresh: true,
        transientEffect: null,
        approvalEffect: {
          kind: 'replace',
          rootProcessId: event.meta.process_id,
          blockers: event.data.approval_blockers.map((blocker) =>
            normalizeApprovalBlocker(blocker, event.meta.action_id)
          ),
        },
      };
    case 'action_step':
      requireMatchingEventIdentity(event.data, event.meta);
      if (
        typeof event.meta.logical_run_id !== 'string' ||
        event.meta.logical_run_id === '' ||
        event.meta.logical_run_id !== event.meta.logical_run_id.trim()
      ) {
        throw new ActionLiveIdentityError('event');
      }
      if (event.data.step_kind === 'assistant') {
        return {
          belongsToActionConversation: true,
          legacyDisposition: 'suppress',
          actionId: event.meta.action_id,
          refresh: true,
          transientEffect: null,
          approvalEffect: null,
        };
      }
      return {
        belongsToActionConversation: true,
        legacyDisposition: 'suppress',
        actionId: event.meta.action_id,
        // A finished Tool is already durable; re-reading the page replaces this
        // transient row with one whose output can be opened, mid-run.
        refresh: event.data.status !== 'processing',
        transientEffect: {
          kind: 'upsert',
          step: {
            processId: event.meta.process_id,
            runId: event.meta.logical_run_id,
            entry: {
              step_kind: 'tool',
              step_id: event.data.step_id,
              step_number: event.data.step_number,
              label: event.data.label,
              status: event.data.status,
              // A step the runtime is still reporting on is doing what it was called for;
              // a denial or an unavailable recorder only shows up in the durable page.
              outcome: 'completed',
              subject: event.data.subject ?? null,
              output_preview: null,
              output_available: false,
              // Attachments, line counts, reached hosts and a saved schedule arrive with the
              // durable page.
              images: [],
              file_edit: null,
              network_hosts: [],
              hook_id: null,
            },
          },
        },
        approvalEffect: null,
      };
    case 'completion_chunk':
      return {
        belongsToActionConversation: true,
        legacyDisposition: 'suppress',
        actionId: event.meta.action_id,
        refresh: false,
        transientEffect: null,
        approvalEffect: null,
      };
    case 'error':
      if (event.meta?.kind !== 'action') return PASS_ROUTE;
      if (
        typeof event.meta.action_id !== 'string' ||
        event.meta.action_id === '' ||
        event.meta.action_id !== event.meta.action_id.trim()
      ) {
        return PASS_ROUTE;
      }
      return {
        belongsToActionConversation: true,
        // Only running_failed is followed by canonical process_completed; other stages stay legacy-visible.
        legacyDisposition: event.meta.stage === 'running_failed' ? 'suppress' : 'pass',
        actionId: event.meta.action_id,
        refresh: true,
        transientEffect: null,
        approvalEffect: null,
      };
    default:
      return PASS_ROUTE;
  }
}

export function reduceActionLiveSnapshot(
  current: ActionLiveSnapshot | null,
  actionId: string,
  effect: ActionLiveTransientEffect
): ActionLiveSnapshot {
  const steps = current?.transientToolSteps ?? [];
  const index = steps.findIndex(
    (step) => step.runId === effect.step.runId && step.entry.step_id === effect.step.entry.step_id
  );
  const transientToolSteps = [...steps];
  if (index === -1) transientToolSteps.push(effect.step);
  else transientToolSteps[index] = effect.step;
  return {
    actionId,
    page: current?.page ?? null,
    pageVersion: current?.pageVersion ?? 0,
    transientToolSteps,
    approvalBlockers: current?.approvalBlockers ?? [],
    userBrowserWaits: current?.userBrowserWaits ?? [],
    appBrowserLive: current?.appBrowserLive ?? false,
    lifecycle: current?.lifecycle ?? null,
  };
}

function findCanonicalToolStep(
  page: ActionConversationPage,
  runId: string,
  stepId: string
): ConversationToolEntry | null {
  const run = page.runs.find((candidate) => candidate.run_id === runId);
  return (
    run?.entries.find(
      (candidate): candidate is ConversationToolEntry =>
        candidate.step_kind === 'tool' && candidate.step_id === stepId
    ) ?? null
  );
}

export function isActionTransientToolStepSuperseded(
  page: ActionConversationPage,
  transient: ActionTransientToolStep
): boolean {
  const canonical = findCanonicalToolStep(page, transient.runId, transient.entry.step_id);
  return Boolean(
    canonical && (canonical.status !== 'processing' || transient.entry.status === 'processing')
  );
}

function transientToolStepKey(step: ActionTransientToolStep): string {
  return JSON.stringify([step.runId, step.entry.step_id]);
}

export function createActionLiveCoordinator(params: {
  latestPages: ActionLatestPages;
  publish: (update: ActionLiveUpdate) => void;
  surfaceRefreshError: (actionId: string, error: unknown) => void;
}): {
  handleEvent: (event: OrchestrationServerEvent) => {
    route: ActionLiveEventRoute;
    refreshDone: Promise<ActionLiveRefreshOutcome> | null;
  };
  refresh: (actionId: string) => Promise<ActionLiveRefreshOutcome>;
  // Returns the Action's root relay process id, which the caller must resume
  // instead of the settled blocker's own process.
  handleApprovalDecisionSettled: (identity: {
    actionId: string;
    processId: string;
    approvalSessionId: string;
    toolRequestId: string;
  }) => string | null;
  handleStreamBoundary: (boundary: {
    kind: 'gap' | 'reconnect';
    actionId: string;
  }) => Promise<ActionLiveRefreshOutcome>;
  // Shows that the Action waits for the user in their browser; the closer ends that wait.
  beginUserBrowserWait: (wait: { actionId: string } & ActionUserBrowserWait) => () => void;
  // Counts one live app page of the Action; the closer ends it.
  beginAppBrowserPage: (actionId: string) => () => void;
  getSnapshot: (actionId: string) => ActionLiveSnapshot | null;
  clearAll: () => void;
} {
  const snapshots = new Map<string, ActionLiveSnapshot>();
  // Action id -> root relay process id, so an approval resume can reattach to the
  // root stream even after a reconnect dropped the transport's own registries.
  const rootProcessIds = new Map<string, string>();
  // The read each refresh applies. The shared reader hands callers that join one read the same
  // promise, so they share one application of its page instead of publishing it twice.
  const flights = new Map<
    string,
    { read: Promise<ActionLatestPageRead>; outcome: Promise<ActionLiveRefreshOutcome> }
  >();
  // When each live notification was observed, as the number of page reads started by then. A
  // page whose read started after it (stamp < readNumber) reflects it and takes over; an earlier
  // page does not, so it neither clears that lifecycle nor drops that finished Tool.
  const observedAt = new Map<string, { lifecycle: number; steps: Map<string, number> }>();
  const observe = (actionId: string) => {
    const existing = observedAt.get(actionId);
    if (existing) return existing;
    const created = { lifecycle: 0, steps: new Map<string, number>() };
    observedAt.set(actionId, created);
    return created;
  };
  // Each Action's waits by their closer's own token, so one ending keeps the others shown.
  const userBrowserWaits = new Map<string, Map<symbol, ActionUserBrowserWait>>();
  // Each Action's live app pages by their closer's own token.
  const appBrowserPages = new Map<string, Set<symbol>>();
  let generation = 0;
  let pageVersion = 0;

  const publishBrowserState = (actionId: string): void => {
    const current = snapshots.get(actionId) ?? null;
    const snapshot: ActionLiveSnapshot = {
      actionId,
      page: current?.page ?? null,
      pageVersion: current?.pageVersion ?? 0,
      transientToolSteps: current?.transientToolSteps ?? [],
      approvalBlockers: current?.approvalBlockers ?? [],
      // One per browser: the wait begun last, as a session moves from debugging off to allow.
      userBrowserWaits: [
        ...new Map(
          [...(userBrowserWaits.get(actionId)?.values() ?? [])].map((wait) => [wait.browser, wait])
        ).values(),
      ],
      appBrowserLive: appBrowserPages.has(actionId),
      lifecycle: current?.lifecycle ?? null,
    };
    snapshots.set(actionId, snapshot);
    params.publish({ kind: 'action_updated', snapshot });
  };

  const applyTransientEffect = (actionId: string, effect: ActionLiveTransientEffect): void => {
    const current = snapshots.get(actionId) ?? null;
    if (current?.page && isActionTransientToolStepSuperseded(current.page, effect.step)) {
      return;
    }
    const next = reduceActionLiveSnapshot(current, actionId, effect);
    const key = transientToolStepKey(effect.step);
    const previous = current?.transientToolSteps.find((step) => transientToolStepKey(step) === key);
    // A repeated report of the same status is not news: the page that showed it still does.
    if (previous?.entry.status !== effect.step.entry.status) {
      observe(actionId).steps.set(key, params.latestPages.readsStarted());
    }
    snapshots.set(actionId, next);
    params.publish({ kind: 'action_updated', snapshot: next });
  };

  const refresh = (actionId: string): Promise<ActionLiveRefreshOutcome> => {
    const pageRead = params.latestPages.read(actionId);
    const joined = flights.get(actionId);
    if (joined?.read === pageRead) return joined.outcome;
    const startedGeneration = generation;
    const promise = (async (): Promise<ActionLiveRefreshOutcome> => {
      try {
        const { page, readNumber } = await pageRead;
        if (startedGeneration !== generation) return 'superseded';
        if (page.action.action_id !== actionId) throw new ActionLiveIdentityError('page');
        const actionIsTerminal = ['success', 'error', 'canceled'].includes(page.action.status);
        // Events asked for a newer read while this one was out, so a terminal page here may be
        // the previous run's end, read before the next run started. Ending the Action on it
        // would drop that run's transients and window binding; the newer read decides instead.
        const newer = flights.get(actionId);
        if (actionIsTerminal && newer && newer.read !== pageRead) return await newer.outcome;
        const current = snapshots.get(actionId);
        const observed = observedAt.get(actionId);
        const reflects = (stamp: number | undefined) => stamp !== undefined && stamp < readNumber;
        // A finished Tool is durable before its event, so a page read after the event shows it.
        const transientToolSteps = actionIsTerminal
          ? []
          : (current?.transientToolSteps ?? []).filter(
              (step) =>
                !(
                  step.entry.status !== 'processing' &&
                  reflects(observed?.steps.get(transientToolStepKey(step)))
                ) && !isActionTransientToolStepSuperseded(page, step)
            );
        const lifecycleAfterRead =
          current?.lifecycle && !reflects(observed?.lifecycle) ? current.lifecycle : null;
        // The conversation page carries no blockers, and the latest run status only
        // reflects the root process, so a nonterminal refresh keeps the WS snapshot
        // intact: subagent blockers stay visible while the root run keeps running.
        const snapshot: ActionLiveSnapshot = {
          actionId,
          page,
          pageVersion: ++pageVersion,
          transientToolSteps,
          approvalBlockers: actionIsTerminal ? [] : (current?.approvalBlockers ?? []),
          userBrowserWaits: actionIsTerminal ? [] : (current?.userBrowserWaits ?? []),
          appBrowserLive: !actionIsTerminal && (current?.appBrowserLive ?? false),
          lifecycle: lifecycleAfterRead,
        };
        snapshots.set(actionId, snapshot);
        params.publish({ kind: 'action_updated', snapshot });
        if (actionIsTerminal) {
          snapshots.delete(actionId);
          observedAt.delete(actionId);
          rootProcessIds.delete(actionId);
          // A wait or page that ends after this publishes nothing: the Action is no longer live.
          userBrowserWaits.delete(actionId);
          appBrowserPages.delete(actionId);
        }
        return 'refreshed';
      } catch (error) {
        if (startedGeneration !== generation) return 'superseded';
        params.surfaceRefreshError(actionId, error);
        return 'failed';
      }
    })().finally(() => {
      if (flights.get(actionId)?.outcome === promise) flights.delete(actionId);
    });
    flights.set(actionId, { read: pageRead, outcome: promise });
    return promise;
  };

  return {
    handleEvent: (event) => {
      const route = routeActionLiveEvent(event);
      if (route.actionId !== null && route.transientEffect !== null) {
        applyTransientEffect(route.actionId, route.transientEffect);
      }
      if (route.actionId !== null && route.approvalEffect !== null) {
        const current = snapshots.get(route.actionId) ?? null;
        const effect = route.approvalEffect;
        const lifecycle = isProcessStartedActionEvent(event)
          ? { processId: event.data.process_id, status: 'processing' as const }
          : isProcessCompletedActionEvent(event)
            ? { processId: event.data.process_id, status: event.data.status }
            : (current?.lifecycle ?? null);
        if (effect.kind === 'replace') rootProcessIds.set(route.actionId, effect.rootProcessId);
        if (effect.kind === 'clear_action') rootProcessIds.delete(route.actionId);
        const approvalBlockers =
          effect.kind === 'replace'
            ? effect.blockers
            : effect.kind === 'clear_action'
              ? []
              : (current?.approvalBlockers ?? []).filter(
                  (blocker) => blocker.processId !== effect.processId
                );
        const changed =
          effect.kind === 'replace'
            ? (current?.approvalBlockers.length ?? 0) > 0 || approvalBlockers.length > 0
            : approvalBlockers.length !== (current?.approvalBlockers.length ?? 0);
        if (lifecycle !== (current?.lifecycle ?? null)) {
          observe(route.actionId).lifecycle = params.latestPages.readsStarted();
        }
        if (changed || lifecycle !== (current?.lifecycle ?? null)) {
          const snapshot: ActionLiveSnapshot = {
            actionId: route.actionId,
            page: current?.page ?? null,
            pageVersion: current?.pageVersion ?? 0,
            transientToolSteps: current?.transientToolSteps ?? [],
            approvalBlockers,
            userBrowserWaits: current?.userBrowserWaits ?? [],
            appBrowserLive: current?.appBrowserLive ?? false,
            lifecycle,
          };
          snapshots.set(route.actionId, snapshot);
          params.publish({ kind: 'action_updated', snapshot });
        }
      }
      return {
        route,
        refreshDone: route.actionId !== null && route.refresh ? refresh(route.actionId) : null,
      };
    },
    refresh,
    handleApprovalDecisionSettled: (identity) => {
      const rootProcessId = rootProcessIds.get(identity.actionId) ?? null;
      const current = snapshots.get(identity.actionId);
      const settlesKnownBlocker = current?.approvalBlockers.some(
        (blocker) =>
          blocker.processId === identity.processId &&
          blocker.approvalSessionId === identity.approvalSessionId &&
          blocker.toolRequestId === identity.toolRequestId
      );
      if (!current || !settlesKnownBlocker) return rootProcessId;
      // A decision releases its whole process back to running, so its remaining
      // blockers are undecidable until the next pause snapshot republishes them.
      const snapshot = {
        ...current,
        approvalBlockers: current.approvalBlockers.filter(
          (blocker) => blocker.processId !== identity.processId
        ),
      };
      snapshots.set(identity.actionId, snapshot);
      params.publish({ kind: 'action_updated', snapshot });
      return rootProcessId;
    },
    handleStreamBoundary: ({ actionId }) => refresh(actionId),
    beginUserBrowserWait: ({ actionId, browser, kind }) => {
      const token = Symbol(browser);
      const waits = userBrowserWaits.get(actionId) ?? new Map<symbol, ActionUserBrowserWait>();
      waits.set(token, { browser, kind });
      userBrowserWaits.set(actionId, waits);
      publishBrowserState(actionId);
      return () => {
        // Gone once the Action ended or every Action was reset.
        if (userBrowserWaits.get(actionId) !== waits || !waits.delete(token)) return;
        if (waits.size === 0) userBrowserWaits.delete(actionId);
        publishBrowserState(actionId);
      };
    },
    beginAppBrowserPage: (actionId) => {
      const token = Symbol(actionId);
      const live = appBrowserPages.get(actionId) ?? new Set<symbol>();
      live.add(token);
      appBrowserPages.set(actionId, live);
      if (live.size === 1) publishBrowserState(actionId);
      return () => {
        // Gone once the Action ended or every Action was reset.
        if (appBrowserPages.get(actionId) !== live || !live.delete(token) || live.size > 0) return;
        appBrowserPages.delete(actionId);
        publishBrowserState(actionId);
      };
    },
    getSnapshot: (actionId) => snapshots.get(actionId) ?? null,
    clearAll: () => {
      generation += 1;
      snapshots.clear();
      observedAt.clear();
      rootProcessIds.clear();
      userBrowserWaits.clear();
      appBrowserPages.clear();
      flights.clear();
      params.publish({ kind: 'reset' });
    },
  };
}
