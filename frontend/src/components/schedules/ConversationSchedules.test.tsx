import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { UiLanguageProvider } from '@/context/UiLanguageContext';
import { t as translate } from '@/i18n/translate';
import type { MessageKey } from '@/i18n/types';

import type { HookEnabledUpdate, HookList } from '../../../electron/src/settings/hooksFetch';
import { ConversationSchedulesButton, ScheduleCards } from './ConversationSchedules';
import { conversationSchedules } from './scheduleSelection';
import { hook } from './scheduleFixtures';
import { SCHEDULES_POLL_MS } from './useSchedules';

const ja = (key: MessageKey, vars?: Record<string, string | number>) => translate('ja', key, vars);

function installBridge(lists: HookList[]) {
  let reads = 0;
  const hooks = {
    list: vi.fn(async () => lists[Math.min(reads++, lists.length - 1)]),
    setEnabled: vi.fn(async (_update: HookEnabledUpdate) => undefined),
  };
  window.electron = { hooks } as unknown as Window['electron'];
  return hooks;
}

/** Opens the header's schedules of the conversation; resolves to their list. */
async function openSchedules(actionId: string) {
  render(
    <UiLanguageProvider initialLanguage="ja">
      <ConversationSchedulesButton select={conversationSchedules(actionId)} />
    </UiLanguageProvider>
  );
  fireEvent.click(
    await screen.findByRole('button', { name: new RegExp(`^${ja('schedules.strip.label')}`) })
  );
  return screen.getByRole('dialog', { name: ja('schedules.strip.label') });
}

const meeting = hook({
  hook_id: 'task.meeting',
  every: null,
  target_action_id: null,
  title: '会議メモ',
  message: '会議のメモを取ってください。',
  on: 'activity',
  match: [{ field: 'bundle_id', op: 'equals', values: ['us.zoom.xos'] }],
});

describe('ConversationSchedulesButton', () => {
  afterEach(() => {
    cleanup();
    vi.useRealTimers();
    delete window.electron;
  });

  // Catches a header that shows another conversation's schedules, or drops one asked for here
  // that starts a new conversation each time and so has no other conversation to show in.
  it('shows the schedules that continue this conversation and those asked for here', async () => {
    installBridge([
      {
        hooks: [
          hook({ hook_id: 'task.daily', offset: '450m' }),
          meeting,
          hook({
            hook_id: 'task.elsewhere',
            created_from_action_id: 'action-2',
            target_action_id: 'action-2',
            message: '別の会話の予定です。',
          }),
        ],
        recording_ready: false,
        watched_message_services: [],
      },
    ]);
    const strip = await openSchedules('action-1');
    const lines = within(strip).getAllByRole('listitem');
    expect(lines).toHaveLength(2);
    expect(lines[0]).toHaveTextContent('毎日 7:30、この会話を続けます。');
    expect(lines[1]).toHaveTextContent(
      'アプリの識別子が『us.zoom.xos』のウィンドウになったとき、毎回新しい会話を始めます。'
    );
    // Recording is off, so the window schedule says it sees nothing for now.
    expect(lines[1]).toHaveTextContent(ja('schedules.notWatching'));
    expect(lines[0]).not.toHaveTextContent(ja('schedules.notWatching'));
  });

  // Catches a microphone schedule with no condition read as a repeat with no time, or
  // looking on while recording is off and it hears nothing.
  it('words a microphone schedule with no condition, and says it is not watching', async () => {
    installBridge([
      {
        hooks: [
          hook({ hook_id: 'task.daily', offset: '450m' }),
          hook({ hook_id: 'task.mic', every: null, on: 'microphone', match: [] }),
        ],
        recording_ready: false,
        watched_message_services: [],
      },
    ]);
    const strip = await openSchedules('action-1');
    const lines = within(strip).getAllByRole('listitem');
    expect(lines[1]).toHaveTextContent(
      'どれかのアプリがマイクを使い始めたとき、この会話を続けます。'
    );
    expect(lines[1]).toHaveTextContent(ja('schedules.notWatching'));
    // A repeat still reads as one and needs no recording.
    expect(lines[0]).toHaveTextContent('毎日 7:30、この会話を続けます。');
    expect(lines[0]).not.toHaveTextContent(ja('schedules.notWatching'));
  });

  // Catches a message schedule shown as watching while the service it waits on cannot be read,
  // or shown as not watching while it can.
  it('says a message schedule is not watching while its service cannot be read', async () => {
    const fromVenue = (hookId: string, service: string) =>
      hook({
        hook_id: hookId,
        every: null,
        on: 'message',
        match: [
          { field: 'service', op: 'equals', values: [service] },
          { field: 'sender', op: 'contains', values: ['hall@example.com'] },
        ],
      });
    installBridge([
      {
        hooks: [fromVenue('task.mail', 'gmail'), fromVenue('task.chat', 'Slack')],
        recording_ready: true,
        watched_message_services: ['Gmail'],
      },
    ]);
    const strip = await openSchedules('action-1');
    const lines = within(strip).getAllByRole('listitem');
    expect(lines[0]).toHaveTextContent(
      'gmailで、送り主に『hall@example.com』を含むメールが届いたとき'
    );
    expect(lines[0]).not.toHaveTextContent(ja('schedules.notWatchingService'));
    expect(lines[1]).toHaveTextContent(ja('schedules.notWatchingService'));
  });

  // Catches 「オンに戻す」 that switches another schedule, or a list still showing it turned off.
  it('turns a schedule that failures turned off back on', async () => {
    const stopped = hook({ stopped_reason: 'turn_failed', offset: '450m' });
    const bridge = installBridge([
      { hooks: [stopped], recording_ready: true, watched_message_services: [] },
      {
        hooks: [{ ...stopped, stopped_reason: null }],
        recording_ready: true,
        watched_message_services: [],
      },
    ]);
    await openSchedules('action-1');

    expect(
      await screen.findByText(ja('schedules.strip.stoppedTurn', { when: '毎日 7:30' }))
    ).toBeVisible();
    fireEvent.click(screen.getByRole('button', { name: ja('schedules.resume') }));

    expect(await screen.findByRole('switch', { name: ja('schedules.switch') })).toBeChecked();
    expect(bridge.setEnabled).toHaveBeenCalledWith({ hook_id: 'task.one', enabled: true });
    await waitFor(() =>
      expect(screen.queryByRole('button', { name: ja('schedules.resume') })).toBeNull()
    );
  });

  // Catches a list that shows a schedule on after it stopped: the stop lands a few seconds
  // after its turn ends, with nothing else for the window to hear.
  it('shows a schedule that stopped after its turn without being told', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    const daily = hook({ offset: '450m' });
    installBridge([
      { hooks: [daily], recording_ready: true, watched_message_services: [] },
      {
        hooks: [{ ...daily, stopped_reason: 'turn_failed' }],
        recording_ready: true,
        watched_message_services: [],
      },
    ]);
    await openSchedules('action-1');
    expect(await screen.findByRole('switch', { name: ja('schedules.switch') })).toBeChecked();

    act(() => vi.advanceTimersByTime(SCHEDULES_POLL_MS));

    expect(await screen.findByRole('button', { name: ja('schedules.resume') })).toBeVisible();
    expect(screen.queryByRole('switch')).toBeNull();
  });

  // Catches a conversation with no schedules hiding the icon, so the user never learns they can
  // ask for one, or a popover that says there are none before the list has answered.
  it('shows the icon with no count on a conversation with none, and says so once known', async () => {
    let answer: (list: HookList) => void = () => undefined;
    const list = vi.fn(() => new Promise<HookList>((resolve) => (answer = resolve)));
    window.electron = { hooks: { list } } as unknown as Window['electron'];
    render(
      <UiLanguageProvider initialLanguage="ja">
        <ConversationSchedulesButton select={conversationSchedules('action-2')} />
      </UiLanguageProvider>
    );
    fireEvent.click(screen.getByRole('button', { name: ja('schedules.strip.label') }));
    const popover = screen.getByRole('dialog', { name: ja('schedules.strip.label') });
    expect(popover).toHaveTextContent(ja('schedules.settings.loading'));

    await act(async () =>
      answer({ hooks: [hook()], recording_ready: true, watched_message_services: [] })
    );
    expect(popover).toHaveTextContent(ja('schedules.strip.empty'));
    expect(within(popover).queryByRole('listitem')).toBeNull();
    expect(screen.getByRole('button', { name: ja('schedules.strip.label') })).toHaveTextContent(
      /^$/
    );
  });
});

describe('ScheduleCards', () => {
  afterEach(() => {
    cleanup();
    delete window.electron;
  });

  // Catches a card where what the schedule sends cannot be read, or lies open in the conversation,
  // or whose switch changes another schedule.
  it('says when each schedule runs, opens what it sends, and switches it off there', async () => {
    const bridge = installBridge([
      { hooks: [hook({ offset: '450m' })], recording_ready: true, watched_message_services: [] },
      {
        hooks: [hook({ offset: '450m', enabled: false })],
        recording_ready: true,
        watched_message_services: [],
      },
    ]);
    render(
      <UiLanguageProvider initialLanguage="ja">
        <ScheduleCards select={(candidate) => candidate.hook_id === 'task.one'} />
      </UiLanguageProvider>
    );

    const cards = await screen.findByRole('list', { name: ja('schedules.strip.label') });
    expect(within(cards).getByRole('listitem')).toHaveTextContent(/^毎日 7:30/);
    const message = within(cards).getByText(hook().message, { selector: 'p' });
    expect(message).not.toBeVisible();
    fireEvent.click(within(cards).getByText(ja('overlay.approvalRequired.hook.message')));
    expect(message).toBeVisible();
    fireEvent.click(within(cards).getByRole('switch'));
    expect(bridge.setEnabled).toHaveBeenCalledWith({ hook_id: 'task.one', enabled: false });
    await waitFor(() => expect(within(cards).getByRole('switch')).not.toBeChecked());
  });

  // Catches a card still showing a schedule on after it was switched off from the header, until
  // the next read seconds later.
  it('shows a switch made from the header at once', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    const daily = hook({ offset: '450m' });
    const bridge = installBridge([
      { hooks: [daily], recording_ready: true, watched_message_services: [] },
      { hooks: [daily], recording_ready: true, watched_message_services: [] },
      {
        hooks: [{ ...daily, enabled: false }],
        recording_ready: true,
        watched_message_services: [],
      },
    ]);
    render(
      <UiLanguageProvider initialLanguage="ja">
        <ScheduleCards select={conversationSchedules('action-1')} />
        <ConversationSchedulesButton select={conversationSchedules('action-1')} />
      </UiLanguageProvider>
    );
    const cards = await screen.findByRole('list', { name: ja('schedules.strip.label') });
    fireEvent.click(await screen.findByRole('button', { name: /^この会話の予定/ }));
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('switch'));

    expect(bridge.setEnabled).toHaveBeenCalledWith({ hook_id: 'task.one', enabled: false });
    await waitFor(() => expect(within(cards).getByRole('switch')).not.toBeChecked());
  });

  // Catches two schedules at the same time whose switches read the same, so a screen reader
  // cannot tell which one it turns off.
  it('tells apart the switches of schedules at the same time by what they send', async () => {
    installBridge([
      {
        hooks: [
          hook({ hook_id: 'task.a', message: '売上の数字を集計してください。' }),
          hook({ hook_id: 'task.b', message: '在庫の残りを確かめてください。' }),
        ],
        recording_ready: true,
        watched_message_services: [],
      },
    ]);
    render(
      <UiLanguageProvider initialLanguage="ja">
        <ScheduleCards select={() => true} />
      </UiLanguageProvider>
    );

    const switches = await screen.findAllByRole('switch', { name: ja('schedules.switch') });
    expect(switches[0]).toHaveAccessibleDescription('毎日 0:00 売上の数字を集計してください。');
    expect(switches[1]).toHaveAccessibleDescription('毎日 0:00 在庫の残りを確かめてください。');
  });

  // Catches a conversation that breaks where schedules may not be read, as in the small window,
  // which main refuses them.
  it('shows nothing where the schedules cannot be read', async () => {
    const list = vi.fn(async () => {
      throw new Error('not allowed from this window');
    });
    window.electron = { hooks: { list } } as unknown as Window['electron'];
    render(
      <UiLanguageProvider initialLanguage="ja">
        <ScheduleCards select={() => true} />
        <ConversationSchedulesButton select={() => true} />
      </UiLanguageProvider>
    );
    await waitFor(() => expect(list).toHaveBeenCalledTimes(2));
    expect(screen.queryByRole('list')).toBeNull();
    expect(screen.queryByRole('button')).toBeNull();
  });
});
