import { afterEach, describe, expect, it, vi } from 'vitest';

import { t as translate } from '@/i18n/translate';
import type { MessageKey, UiLanguage } from '@/i18n/types';

import { hook } from './scheduleFixtures';
import {
  describeTrigger,
  formatInstant,
  notWatchingKey,
  type ScheduleFieldMatch,
} from './scheduleText';

describe('formatInstant', () => {
  afterEach(() => vi.useRealTimers());

  // Catches a weekday off by the time zone, and a moment in another year read as this one's.
  it('names the weekday, and the year only when it is not this one', () => {
    vi.useFakeTimers({ toFake: ['Date'] });
    vi.setSystemTime(new Date(2026, 5, 1));
    const thisYear = new Date(2026, 10, 30, 9, 0).toISOString();
    const nextYear = new Date(2027, 10, 30, 9, 0).toISOString();

    expect(formatInstant(thisYear, 'ja')).toBe('11月30日(月) 9:00');
    expect(formatInstant(nextYear, 'ja')).toBe('2027年11月30日(火) 9:00');
    expect(formatInstant(thisYear, 'en')).toBe('Mon, Nov 30, 9:00 AM');
  });
});

describe('notWatchingKey', () => {
  const fromVenue = hook({
    on: 'message',
    every: null,
    match: [{ field: 'service', op: 'equals', values: ['Slack'] }],
  });

  // Catches a message schedule called not watching before any check has said so, or watching
  // once the last check could not read its service.
  it('says nothing until a check has, then follows the last check', () => {
    expect(
      notWatchingKey(fromVenue, { recording_ready: true, watched_message_services: null })
    ).toBeNull();
    expect(
      notWatchingKey(fromVenue, { recording_ready: true, watched_message_services: ['Gmail'] })
    ).toBe('schedules.notWatchingService');
    expect(
      notWatchingKey(fromVenue, { recording_ready: true, watched_message_services: ['Slack'] })
    ).toBeNull();
  });
});

describe('describeTrigger for a message', () => {
  const services: Record<string, ScheduleFieldMatch[]> = {
    none: [],
    gmail: [{ field: 'service', op: 'equals', values: ['Gmail'] }],
    slack: [{ field: 'service', op: 'equals', values: ['Slack'] }],
    both: [{ field: 'service', op: 'equals', values: ['Gmail', 'Slack'] }],
  };
  const others: Record<string, ScheduleFieldMatch[]> = {
    none: [],
    sender: [{ field: 'sender', op: 'contains', values: ['tanaka@example.co.jp'] }],
    subject: [{ field: 'subject', op: 'contains', values: ['見積', 'quote'] }],
    text: [{ field: 'text', op: 'contains', values: ['至急'] }],
    channel: [{ field: 'channel', op: 'equals', values: ['sales'] }],
    two: [
      { field: 'sender', op: 'contains', values: ['tanaka'] },
      { field: 'subject', op: 'contains', values: ['見積'] },
    ],
  };

  // Catches the service worded as one more condition, mail called a message or a chat message
  // called mail, and a condition left out, in every combination a message trigger can have.
  it.each([
    ['ja', 'none', 'sender', '送り主に『tanaka@example.co.jp』を含むメッセージが届いたとき'],
    ['ja', 'none', 'subject', '件名に『見積』か『quote』を含むメッセージが届いたとき'],
    ['ja', 'none', 'text', '本文に『至急』を含むメッセージが届いたとき'],
    ['ja', 'none', 'channel', 'チャンネルが『sales』のメッセージが届いたとき'],
    ['ja', 'none', 'two', '送り主に『tanaka』を含み、件名に『見積』を含むメッセージが届いたとき'],
    ['ja', 'gmail', 'none', 'Gmailでメールが届いたとき'],
    ['ja', 'gmail', 'sender', 'Gmailで、送り主に『tanaka@example.co.jp』を含むメールが届いたとき'],
    ['ja', 'gmail', 'subject', 'Gmailで、件名に『見積』か『quote』を含むメールが届いたとき'],
    ['ja', 'gmail', 'text', 'Gmailで、本文に『至急』を含むメールが届いたとき'],
    ['ja', 'gmail', 'channel', 'Gmailで、チャンネルが『sales』のメールが届いたとき'],
    [
      'ja',
      'gmail',
      'two',
      'Gmailで、送り主に『tanaka』を含み、件名に『見積』を含むメールが届いたとき',
    ],
    ['ja', 'slack', 'none', 'Slackでメッセージが届いたとき'],
    [
      'ja',
      'slack',
      'sender',
      'Slackで、送り主に『tanaka@example.co.jp』を含むメッセージが届いたとき',
    ],
    ['ja', 'slack', 'subject', 'Slackで、件名に『見積』か『quote』を含むメッセージが届いたとき'],
    ['ja', 'slack', 'text', 'Slackで、本文に『至急』を含むメッセージが届いたとき'],
    ['ja', 'slack', 'channel', 'Slackで、チャンネルが『sales』のメッセージが届いたとき'],
    [
      'ja',
      'slack',
      'two',
      'Slackで、送り主に『tanaka』を含み、件名に『見積』を含むメッセージが届いたとき',
    ],
    ['ja', 'both', 'none', 'GmailかSlackでメッセージが届いたとき'],
    [
      'ja',
      'both',
      'sender',
      'GmailかSlackで、送り主に『tanaka@example.co.jp』を含むメッセージが届いたとき',
    ],
    [
      'ja',
      'both',
      'subject',
      'GmailかSlackで、件名に『見積』か『quote』を含むメッセージが届いたとき',
    ],
    ['ja', 'both', 'text', 'GmailかSlackで、本文に『至急』を含むメッセージが届いたとき'],
    ['ja', 'both', 'channel', 'GmailかSlackで、チャンネルが『sales』のメッセージが届いたとき'],
    [
      'ja',
      'both',
      'two',
      'GmailかSlackで、送り主に『tanaka』を含み、件名に『見積』を含むメッセージが届いたとき',
    ],
    ['en', 'none', 'sender', 'When a message arrives where sender contains “tanaka@example.co.jp”'],
    ['en', 'none', 'subject', 'When a message arrives where subject contains “見積” or “quote”'],
    ['en', 'none', 'text', 'When a message arrives where text contains “至急”'],
    ['en', 'none', 'channel', 'When a message arrives where channel is “sales”'],
    [
      'en',
      'none',
      'two',
      'When a message arrives where sender contains “tanaka”, and subject contains “見積”',
    ],
    ['en', 'gmail', 'none', 'When an email arrives in Gmail'],
    [
      'en',
      'gmail',
      'sender',
      'When an email arrives in Gmail where sender contains “tanaka@example.co.jp”',
    ],
    [
      'en',
      'gmail',
      'subject',
      'When an email arrives in Gmail where subject contains “見積” or “quote”',
    ],
    ['en', 'gmail', 'text', 'When an email arrives in Gmail where text contains “至急”'],
    ['en', 'gmail', 'channel', 'When an email arrives in Gmail where channel is “sales”'],
    [
      'en',
      'gmail',
      'two',
      'When an email arrives in Gmail where sender contains “tanaka”, and subject contains “見積”',
    ],
    ['en', 'slack', 'none', 'When a message arrives in Slack'],
    [
      'en',
      'slack',
      'sender',
      'When a message arrives in Slack where sender contains “tanaka@example.co.jp”',
    ],
    [
      'en',
      'slack',
      'subject',
      'When a message arrives in Slack where subject contains “見積” or “quote”',
    ],
    ['en', 'slack', 'text', 'When a message arrives in Slack where text contains “至急”'],
    ['en', 'slack', 'channel', 'When a message arrives in Slack where channel is “sales”'],
    [
      'en',
      'slack',
      'two',
      'When a message arrives in Slack where sender contains “tanaka”, and subject contains “見積”',
    ],
    ['en', 'both', 'none', 'When a message arrives in Gmail or Slack'],
    [
      'en',
      'both',
      'sender',
      'When a message arrives in Gmail or Slack where sender contains “tanaka@example.co.jp”',
    ],
    [
      'en',
      'both',
      'subject',
      'When a message arrives in Gmail or Slack where subject contains “見積” or “quote”',
    ],
    ['en', 'both', 'text', 'When a message arrives in Gmail or Slack where text contains “至急”'],
    ['en', 'both', 'channel', 'When a message arrives in Gmail or Slack where channel is “sales”'],
    [
      'en',
      'both',
      'two',
      'When a message arrives in Gmail or Slack where sender contains “tanaka”, and subject contains “見積”',
    ],
  ])('%s, service %s, conditions %s', (language, service, conditions, expected) => {
    const t = (key: MessageKey, vars?: Record<string, string | number>) =>
      translate(language as UiLanguage, key, vars);
    expect(
      describeTrigger(
        { kind: 'on', on: 'message', match: [...services[service], ...others[conditions]] },
        t,
        language as UiLanguage
      )
    ).toBe(expected);
  });
});

describe('describeTrigger for a calendar change', () => {
  const change = (...values: string[]): ScheduleFieldMatch => ({
    field: 'change',
    op: 'equals',
    values,
  });
  const role = (value: string): ScheduleFieldMatch => ({
    field: 'organized_by',
    op: 'equals',
    values: [value],
  });
  const title: ScheduleFieldMatch = { field: 'title', op: 'contains', values: ['展示会'] };
  const organizer: ScheduleFieldMatch = {
    field: 'organizer',
    op: 'contains',
    values: ['buyer@example.com'],
  };

  // Catches the change worded as a condition instead of what happens, every change left
  // unsaid when none is named, and whose event it is dropped or worded as a field.
  it.each([
    ['ja', [change('created')], 'Googleカレンダーで予定が入ったとき'],
    [
      'ja',
      [role('me'), title],
      'Googleカレンダーで、自分が主催し、予定名に『展示会』を含む予定が入ったか変わったか取り消されたとき',
    ],
    [
      'ja',
      [change('cancelled'), role('someone_else')],
      'Googleカレンダーで、ほかの人が主催する予定が取り消されたとき',
    ],
    [
      'ja',
      [change('created', 'updated'), title, organizer],
      'Googleカレンダーで、予定名に『展示会』を含み、主催者に『buyer@example.com』を含む予定が入ったか変わったとき',
    ],
    ['en', [change('created')], 'When an event is added in Google Calendar'],
    [
      'en',
      [role('me'), title],
      'When an event is added, changed or cancelled in Google Calendar where you organize it, and title contains “展示会”',
    ],
    [
      'en',
      [change('cancelled'), role('someone_else')],
      'When an event is cancelled in Google Calendar where someone else organizes it',
    ],
    [
      'en',
      [change('created', 'updated'), title, organizer],
      'When an event is added or changed in Google Calendar where title contains “展示会”, and organizer contains “buyer@example.com”',
    ],
  ] as const)('%s: %#', (language, match, expected) => {
    const t = (key: MessageKey, vars?: Record<string, string | number>) =>
      translate(language, key, vars);
    expect(describeTrigger({ kind: 'on', on: 'calendar', match }, t, language)).toBe(expected);
  });
});

describe('notWatchingKey for a calendar schedule', () => {
  const added = hook({
    on: 'calendar',
    every: null,
    match: [{ field: 'change', op: 'equals', values: ['created'] }],
  });

  // Catches a calendar schedule judged by the mail and chat services, or said to watch while
  // the last check could not read the calendar.
  it('follows whether the last check read the calendar', () => {
    expect(
      notWatchingKey(added, { recording_ready: true, watched_message_services: ['Gmail'] })
    ).toBe('schedules.notWatchingCalendar');
    expect(
      notWatchingKey(added, {
        recording_ready: true,
        watched_message_services: ['Google Calendar'],
      })
    ).toBeNull();
  });
});

describe('describeTrigger for a drive change', () => {
  const change = (value: string): ScheduleFieldMatch => ({
    field: 'change',
    op: 'equals',
    values: [value],
  });
  const editedBy = (value: string): ScheduleFieldMatch => ({
    field: 'edited_by',
    op: 'equals',
    values: [value],
  });
  const name: ScheduleFieldMatch = { field: 'file_name', op: 'contains', values: ['見積'] };

  // Catches a drive schedule with no condition worded as an empty one, who changed the file
  // dropped or worded as a field, and the change worded as a condition.
  it.each([
    ['ja', [], 'Googleドライブでファイルが追加されたか変更されたとき'],
    [
      'ja',
      [editedBy('someone_else'), name],
      'Googleドライブで、ほかの人がファイル名に『見積』を含むファイルを追加したか変更したとき',
    ],
    ['ja', [change('created'), editedBy('me')], 'Googleドライブで、自分がファイルを追加したとき'],
    [
      'ja',
      [change('updated'), name],
      'Googleドライブで、ファイル名に『見積』を含むファイルが変更されたとき',
    ],
    ['en', [], 'When a file is added or changed in Google Drive'],
    [
      'en',
      [editedBy('someone_else'), name],
      'When a file is added or changed by someone else in Google Drive where file name contains “見積”',
    ],
    ['en', [change('created'), editedBy('me')], 'When a file is added by you in Google Drive'],
  ] as const)('%s: %#', (language, match, expected) => {
    const t = (key: MessageKey, vars?: Record<string, string | number>) =>
      translate(language, key, vars);
    expect(describeTrigger({ kind: 'on', on: 'drive', match }, t, language)).toBe(expected);
  });
});

describe('notWatchingKey for a drive schedule', () => {
  // Catches a drive schedule judged by whether the calendar or mail was read.
  it('follows whether the last check read the drive', () => {
    const files = hook({ on: 'drive', every: null, match: [] });
    expect(
      notWatchingKey(files, {
        recording_ready: true,
        watched_message_services: ['Google Calendar'],
      })
    ).toBe('schedules.notWatchingDrive');
    expect(
      notWatchingKey(files, { recording_ready: true, watched_message_services: ['Google Drive'] })
    ).toBeNull();
  });
});
