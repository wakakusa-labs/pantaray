import { getLocaleForUiLanguage } from '@/i18n/translate';
import type { MessageKey, UiLanguage } from '@/i18n/types';

import type { HookList, HookView } from '../../../electron/src/settings/hooksFetch';

type Translate = (key: MessageKey, vars?: Record<string, string | number>) => string;

export type ScheduleFieldMatch = {
  field: string;
  op: 'equals' | 'contains';
  values: readonly string[];
};

/**
 * When a schedule sends: once `at`, every calendar unit or duration (`offset` after each
 * unit's start), or each time event `on` happens with fields that match every field of
 * `match`. The approval panel reads it from the tool's arguments; the screens that show a
 * saved schedule word it here too, so the user sees the text they approved.
 */
export type ScheduleTrigger =
  | { kind: 'at'; at: string }
  | { kind: 'every'; every: string; offset: string | null }
  | { kind: 'on'; on: NonNullable<HookView['on']>; match: readonly ScheduleFieldMatch[] };

export const hookTrigger = (hook: HookView): ScheduleTrigger =>
  hook.on
    ? { kind: 'on', on: hook.on, match: hook.match }
    : hook.at
      ? { kind: 'at', at: hook.at }
      : { kind: 'every', every: hook.every ?? '', offset: hook.offset };

const DURATION_UNIT_SECONDS: Record<string, number> = { s: 1, m: 60, h: 3600, d: 86400 };
const DURATION_UNITS = ['s', 'm', 'h', 'd'];

// The runtime writes every duration as one number and unit, such as 30m.
function durationSeconds(text: string | null): number {
  const match = text ? /^(\d+)([smhd])$/.exec(text) : null;
  return match ? Number(match[1]) * DURATION_UNIT_SECONDS[match[2]] : 0;
}

function pad(value: number): string {
  return String(value).padStart(2, '0');
}

/**
 * A moment on local wall time, as the schedule fires on it: 「11月30日(月) 9:00」,
 * "Mon, Nov 30, 9:00 AM", with the year only when it is not this one.
 */
export function formatInstant(text: string, language: UiLanguage): string {
  const date = new Date(text);
  if (Number.isNaN(date.getTime())) return text;
  return new Intl.DateTimeFormat(getLocaleForUiLanguage(language), {
    year: date.getFullYear() === new Date().getFullYear() ? undefined : 'numeric',
    month: 'short',
    day: 'numeric',
    weekday: 'short',
    hour: 'numeric',
    minute: '2-digit',
  }).format(date);
}

// A calendar unit fires at its start on local time plus the offset: weeks start on
// Monday and months on the 1st.
function describeTime(every: string, offsetText: string | null, t: Translate): string {
  const offset = durationSeconds(offsetText);
  const days = Math.floor(offset / 86400);
  const time = `${Math.floor((offset % 86400) / 3600)}:${pad(Math.floor((offset % 3600) / 60))}`;
  switch (every) {
    case 'hour':
      return t('overlay.approvalRequired.hook.everyHour', { minute: pad(Math.floor(offset / 60)) });
    case 'day':
      return t('overlay.approvalRequired.hook.everyDay', { time });
    case 'week':
      return t('overlay.approvalRequired.hook.everyWeek', {
        weekday: t('overlay.approvalRequired.hook.weekdays').split(',')[days % 7] ?? '',
        time,
      });
    case 'month':
      return t('overlay.approvalRequired.hook.everyMonth', { day: String(days + 1), time });
    // A quarter's offset may run past its first month (up to 89 days), so only an
    // offset inside the shortest month reads as a day of that month.
    case 'quarter':
      return days < 28
        ? t('overlay.approvalRequired.hook.everyQuarter', { day: String(days + 1), time })
        : t('overlay.approvalRequired.hook.everyQuarterAfter', { days: String(days), time });
  }
  const match = /^(\d+)([smhd])$/.exec(every);
  if (!match) return every;
  return t('overlay.approvalRequired.hook.everyDuration', {
    count: match[1],
    unit:
      t('overlay.approvalRequired.hook.units').split(',')[DURATION_UNITS.indexOf(match[2])] ??
      match[2],
  });
}

// The fields a condition can name; the runtime refuses any other.
const ACTIVITY_FIELD_KEYS: Record<string, MessageKey> = {
  app_name: 'overlay.approvalRequired.hook.field.appName',
  bundle_id: 'overlay.approvalRequired.hook.field.bundleId',
  window_title: 'overlay.approvalRequired.hook.field.windowTitle',
};
// A microphone use is matched on the window its app had when the use started.
const MICROPHONE_FIELD_KEYS: Record<string, MessageKey> = {
  ...ACTIVITY_FIELD_KEYS,
  window_title: 'overlay.approvalRequired.hook.field.windowTitleAtStart',
};

// A message's service is named before its other conditions, not as one of them.
const MESSAGE_FIELD_KEYS: Record<string, MessageKey> = {
  sender: 'overlay.approvalRequired.hook.field.sender',
  subject: 'overlay.approvalRequired.hook.field.subject',
  text: 'overlay.approvalRequired.hook.field.text',
  channel: 'overlay.approvalRequired.hook.field.channel',
};

// The condition is worded from the stored match, never from the model's paraphrase:
// every field must match, and a field matches when any one of its values does.
function describeConditions(
  matches: readonly ScheduleFieldMatch[],
  fieldKeys: Record<string, MessageKey>,
  t: Translate
): string {
  return matches
    .map((match, index) =>
      t(
        `overlay.approvalRequired.hook.${match.op}${index === matches.length - 1 ? 'Last' : 'Middle'}`,
        {
          field: fieldKeys[match.field] ? t(fieldKeys[match.field]) : match.field,
          values: match.values
            .map((value) => t('overlay.approvalRequired.hook.quoted', { value }))
            .join(t('overlay.approvalRequired.hook.valueOr')),
        }
      )
    )
    .join('');
}

// A microphone hook may have no condition, and then hears any app.
function describeEvent(trigger: Extract<ScheduleTrigger, { kind: 'on' }>, t: Translate): string {
  switch (trigger.on) {
    case 'activity':
      return t('overlay.approvalRequired.hook.windowAppears', {
        conditions: describeConditions(trigger.match, ACTIVITY_FIELD_KEYS, t),
      });
    case 'microphone':
      return trigger.match.length === 0
        ? t('overlay.approvalRequired.hook.microphoneAnyApp')
        : t('overlay.approvalRequired.hook.microphoneApp', {
            conditions: describeConditions(trigger.match, MICROPHONE_FIELD_KEYS, t),
          });
    case 'message':
      return describeMessage(trigger.match, t);
    case 'calendar':
      return describeCalendar(trigger.match, t);
    case 'drive':
      return describeDrive(trigger.match, t);
  }
}

const CALENDAR_FIELD_KEYS: Record<string, MessageKey> = {
  title: 'overlay.approvalRequired.hook.field.title',
  organizer: 'overlay.approvalRequired.hook.field.organizer',
};
const CALENDAR_CHANGES = ['created', 'updated', 'cancelled'] as const;
const CALENDAR_ROLE_KEYS: Record<string, { middle: MessageKey; last: MessageKey }> = {
  me: {
    middle: 'overlay.approvalRequired.hook.calendar.meMiddle',
    last: 'overlay.approvalRequired.hook.calendar.meLast',
  },
  someone_else: {
    middle: 'overlay.approvalRequired.hook.calendar.someoneElseMiddle',
    last: 'overlay.approvalRequired.hook.calendar.someoneElseLast',
  },
};

// 「Googleカレンダーで、自分が主催し、予定名に『…』を含む予定が入ったとき」: the change as the
// verb, every change when none is named; whose event it is first among the conditions, and
// only when one side is named.
function describeCalendar(matches: readonly ScheduleFieldMatch[], t: Translate): string {
  const change = matches.find((match) => match.field === 'change');
  const role = matches.find((match) => match.field === 'organized_by');
  const others = matches.filter((match) => match !== change && match !== role);
  const verb = change
    ? CALENDAR_CHANGES.filter((value) => change.values.includes(value))
        .map((value) => t(`overlay.approvalRequired.hook.calendar.${value}`))
        .join(t('overlay.approvalRequired.hook.valueOr'))
    : t('overlay.approvalRequired.hook.calendar.any');
  const roleKeys = role?.values.length === 1 ? CALENDAR_ROLE_KEYS[role.values[0]] : undefined;
  const conditions =
    (roleKeys ? t(others.length > 0 ? roleKeys.middle : roleKeys.last) : '') +
    describeConditions(others, CALENDAR_FIELD_KEYS, t);
  return conditions
    ? t('overlay.approvalRequired.hook.calendarChange', { verb, conditions })
    : t('overlay.approvalRequired.hook.calendarChangeAny', { verb });
}

const DRIVE_FIELD_KEYS: Record<string, MessageKey> = {
  file_name: 'overlay.approvalRequired.hook.field.fileName',
  editor: 'overlay.approvalRequired.hook.field.editor',
};
const DRIVE_CHANGES = ['created', 'updated'] as const;
const DRIVE_EDITOR_KEYS: Record<string, MessageKey> = {
  me: 'overlay.approvalRequired.hook.drive.me',
  someone_else: 'overlay.approvalRequired.hook.drive.someoneElse',
};

// 「Googleドライブで、ほかの人がファイル名に『見積』を含むファイルを変更したとき」: the change as
// the verb, either change when none is named; who changed it as its subject, only when one
// side is named.
function describeDrive(matches: readonly ScheduleFieldMatch[], t: Translate): string {
  const change = matches.find((match) => match.field === 'change');
  const editedBy = matches.find((match) => match.field === 'edited_by');
  const others = matches.filter((match) => match !== change && match !== editedBy);
  const whoKey = editedBy?.values.length === 1 ? DRIVE_EDITOR_KEYS[editedBy.values[0]] : undefined;
  const by = whoKey ? 'By' : '';
  const verb = change
    ? DRIVE_CHANGES.filter((value) => change.values.includes(value))
        .map((value) => t(`overlay.approvalRequired.hook.drive.${value}${by}`))
        .join(t('overlay.approvalRequired.hook.valueOr'))
    : t(`overlay.approvalRequired.hook.drive.any${by}`);
  const conditions = describeConditions(others, DRIVE_FIELD_KEYS, t);
  const who = whoKey ? t(whoKey) : '';
  return conditions
    ? t(`overlay.approvalRequired.hook.driveChange${by}`, { verb, who, conditions })
    : t(`overlay.approvalRequired.hook.driveChange${by}Any`, { verb, who });
}

// The services whose messages are mail; a message from any other is a chat message.
const MAIL_SERVICES = new Set(['gmail', 'outlook']);

// 「Gmailで、送り主に『…』を含むメールが届いたとき」: the service first, as where the message
// arrives, and what arrives named as mail only when every service the match names is a mail one.
function describeMessage(matches: readonly ScheduleFieldMatch[], t: Translate): string {
  const service = matches.find((match) => match.field === 'service');
  const others = matches.filter((match) => match !== service);
  const item = t(
    service?.values.every((value) => MAIL_SERVICES.has(value.toLowerCase()))
      ? 'overlay.approvalRequired.hook.item.mail'
      : 'overlay.approvalRequired.hook.item.message'
  );
  const conditions = describeConditions(others, MESSAGE_FIELD_KEYS, t);
  if (!service) return t('overlay.approvalRequired.hook.messageArrives', { item, conditions });
  const services = service.values.join(t('overlay.approvalRequired.hook.valueOr'));
  return others.length === 0
    ? t('overlay.approvalRequired.hook.messageInAny', { item, service: services })
    : t('overlay.approvalRequired.hook.messageIn', { item, service: services, conditions });
}

/** When a schedule sends: a time, or the event it waits for. */
export function describeTrigger(
  trigger: ScheduleTrigger,
  t: Translate,
  language: UiLanguage
): string {
  switch (trigger.kind) {
    case 'at':
      return t('overlay.approvalRequired.hook.once', { time: formatInstant(trigger.at, language) });
    case 'every':
      return describeTime(trigger.every, trigger.offset, t);
    case 'on':
      return describeEvent(trigger, t);
  }
}

/** Whether it may run now: on, not stopped. */
export const isRunning = (hook: HookView) => hook.enabled && hook.stopped_reason === null;

/** What the schedules that wait on an event can hear now. */
export type ScheduleWatching = Pick<HookList, 'recording_ready' | 'watched_message_services'>;

/** Before the list loads, nothing is known. */
export const NOT_WATCHING: ScheduleWatching = {
  recording_ready: false,
  watched_message_services: null,
};

// As the runtime matches: ignoring case, equal to or containing one of the values.
function holds(match: ScheduleFieldMatch, value: string): boolean {
  const text = value.toLowerCase();
  return match.values.some((expected) =>
    match.op === 'equals' ? text === expected.toLowerCase() : text.includes(expected.toLowerCase())
  );
}

// The service a calendar or drive schedule hears, by the name the checks note it under.
const SINGLE_SERVICES: Partial<Record<NonNullable<HookView['on']>, [string, MessageKey]>> = {
  calendar: ['Google Calendar', 'schedules.notWatchingCalendar'],
  drive: ['Google Drive', 'schedules.notWatchingDrive'],
};

/**
 * Why an event schedule that is on hears nothing now, or null when it can or it is not known
 * yet: recording is off, or the last checks read no service it would hear from.
 */
export function notWatchingKey(hook: HookView, watching: ScheduleWatching): MessageKey | null {
  if (!isRunning(hook) || hook.on === null) return null;
  if (!watching.recording_ready) return 'schedules.notWatching';
  if (watching.watched_message_services === null) return null;
  const single = SINGLE_SERVICES[hook.on];
  if (single) return watching.watched_message_services.includes(single[0]) ? null : single[1];
  if (hook.on !== 'message') return null;
  const serviceMatches = hook.match.filter((match) => match.field === 'service');
  return watching.watched_message_services.some((service) =>
    serviceMatches.every((match) => holds(match, service))
  )
    ? null
    : 'schedules.notWatchingService';
}
