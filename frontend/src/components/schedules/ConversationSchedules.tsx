import { CalendarClock } from 'lucide-react';
import { useId, useRef, useState, type ReactNode, type RefObject } from 'react';

import { useI18n } from '@/context/useI18n';
import { useDismissablePopover } from '@/pages/settings/useDismissablePopover';

import type { HookView } from '../../../electron/src/settings/hooksFetch';
import type { ScheduleSelection } from './scheduleSelection';
import { ScheduleSwitch } from './ScheduleSwitch';
import {
  describeTrigger,
  formatInstant,
  hookTrigger,
  NOT_WATCHING,
  notWatchingKey,
  type ScheduleWatching,
  isRunning,
} from './scheduleText';
import { useSchedules } from './useSchedules';
import './schedules.css';

/**
 * Schedules shown in the conversation where they were set: under a suggestion, or after the
 * work that saved them once the user said yes. Each says when it runs and what it sends, and is
 * switched off and on there.
 */
export function ScheduleCards({ select }: { select: ScheduleSelection }) {
  const { t } = useI18n();
  const { list, setEnabled } = useSchedules();
  const hooks = list?.hooks.filter(select) ?? [];
  if (hooks.length === 0) return null;
  return (
    <ul className="schedule-cards" aria-label={t('schedules.strip.label')}>
      {hooks.map((hook) => (
        <ScheduleLine
          key={hook.hook_id}
          hook={hook}
          detail="card"
          watching={list ?? NOT_WATCHING}
          setEnabled={setEnabled}
        />
      ))}
    </ul>
  );
}

/**
 * The conversation header's way to every schedule of the conversation at once: an icon with
 * their count, opening them in a popover. With none it still shows, so the user learns they can
 * ask for one; where the schedules cannot be read at all, as in the small window, it does not.
 */
export function ConversationSchedulesButton({ select }: { select: ScheduleSelection }) {
  const { t } = useI18n();
  const { list, loadFailed, setEnabled } = useSchedules();
  const [open, setOpen] = useState(false);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const popoverId = useId();
  if (list === null && loadFailed) return null;
  const hooks = list?.hooks.filter(select) ?? [];
  const label = t('schedules.strip.label');
  return (
    <span className="conversation-schedules-button">
      <button
        ref={triggerRef}
        type="button"
        className="action-task__icon-button conversation-schedules-button__trigger"
        aria-label={hooks.length > 0 ? `${label} ${hooks.length}` : label}
        aria-haspopup="dialog"
        aria-expanded={open}
        aria-controls={open ? popoverId : undefined}
        data-tooltip={label}
        onClick={() => setOpen(!open)}
      >
        <CalendarClock size={17} strokeWidth={1.8} aria-hidden />
        {hooks.length > 0 ? <span aria-hidden>{hooks.length}</span> : null}
      </button>
      {open ? (
        <SchedulesPopover
          id={popoverId}
          label={label}
          triggerRef={triggerRef}
          onDismiss={() => setOpen(false)}
        >
          {hooks.length > 0 ? (
            <ul className="conversation-schedules">
              {hooks.map((hook) => (
                <ScheduleLine
                  key={hook.hook_id}
                  hook={hook}
                  detail="full"
                  watching={list ?? NOT_WATCHING}
                  setEnabled={setEnabled}
                />
              ))}
            </ul>
          ) : (
            <p className="conversation-schedules-empty">
              {t(list === null ? 'schedules.settings.loading' : 'schedules.strip.empty')}
            </p>
          )}
        </SchedulesPopover>
      ) : null}
    </span>
  );
}

function SchedulesPopover({
  id,
  label,
  triggerRef,
  onDismiss,
  children,
}: {
  id: string;
  label: string;
  triggerRef: RefObject<HTMLButtonElement>;
  onDismiss: () => void;
  children: ReactNode;
}) {
  const { popoverRef } = useDismissablePopover({ isOpen: true, triggerRef, onDismiss });
  return (
    <div
      ref={popoverRef}
      id={id}
      className="conversation-schedules-popover"
      role="dialog"
      aria-label={label}
      tabIndex={-1}
    >
      {children}
    </div>
  );
}

function ScheduleLine({
  hook,
  detail,
  watching,
  setEnabled,
}: {
  hook: HookView;
  /**
   * A card says when it runs and shows what it sends; the full line also says where it goes and
   * when it runs next, with what it sends folded.
   */
  detail: 'card' | 'full';
  watching: ScheduleWatching;
  setEnabled: (hookId: string, enabled: boolean) => Promise<boolean>;
}) {
  const { t, language } = useI18n();
  const textId = useId();
  const messageId = useId();
  // Its words and the head of what it sends tell apart schedules that run at the same time.
  const describedBy = `${textId} ${messageId}`;
  const [pending, setPending] = useState(false);
  const [failed, setFailed] = useState(false);
  const change = async (enabled: boolean) => {
    setPending(true);
    setFailed(false);
    const changed = await setEnabled(hook.hook_id, enabled);
    setPending(false);
    setFailed(!changed);
  };

  const when = describeTrigger(hookTrigger(hook), t, language);
  // A TODO's schedule continues the TODO's conversation, also before it has started.
  const newSession = hook.todo_id === null && hook.target_action_id === null;
  const stopped = hook.stopped_reason;
  let text: string;
  let note: string | null = null;
  if (stopped) {
    text = t(
      stopped === 'turn_failed' ? 'schedules.strip.stoppedTurn' : 'schedules.strip.stoppedStart',
      { when }
    );
    // A turn that failed here shows in this conversation; one that started its own, there.
    if (stopped === 'turn_failed' && newSession) note = t('schedules.strip.failedThere');
  } else {
    const sentence = t('schedules.strip.line', {
      when,
      destination: t(
        newSession
          ? 'overlay.approvalRequired.hook.newSession'
          : 'overlay.approvalRequired.hook.thisSession'
      ),
    });
    text =
      detail === 'card'
        ? when
        : isRunning(hook) && hook.next_fire_at
          ? t('schedules.strip.withNext', {
              sentence,
              time: formatInstant(hook.next_fire_at, language),
            })
          : sentence;
    const notWatching = notWatchingKey(hook, watching);
    if (notWatching) note = t(notWatching);
  }

  return (
    <li className="conversation-schedule">
      <CalendarClock
        size={16}
        strokeWidth={1.8}
        aria-hidden="true"
        className="conversation-schedule__icon"
      />
      <div className="conversation-schedule__copy">
        <p
          id={textId}
          className={
            stopped
              ? 'conversation-schedule__text conversation-schedule__text--turn'
              : hook.enabled
                ? 'conversation-schedule__text'
                : 'conversation-schedule__text conversation-schedule__text--off'
          }
        >
          {text}
        </p>
        {note ? <p className="conversation-schedule__note">{note}</p> : null}
        {detail === 'card' ? (
          <div className="conversation-schedule__message">
            <p>{hook.message}</p>
          </div>
        ) : (
          <details className="conversation-schedule__message">
            <summary>{t('overlay.approvalRequired.hook.message')}</summary>
            <p>{hook.message}</p>
          </details>
        )}
        {/* Its controls name it by the head of what it sends, not the whole of it. */}
        <span id={messageId} hidden>
          {messageHead(hook.message)}
        </span>
        {failed ? (
          <p className="conversation-schedule__note settings-section-error" role="alert">
            {t('schedules.changeFailed')}
          </p>
        ) : null}
      </div>
      {stopped ? (
        <button
          type="button"
          className="history-filter-button todo-import__register"
          aria-describedby={describedBy}
          disabled={pending}
          onClick={() => void change(true)}
        >
          {t('schedules.resume')}
        </button>
      ) : (
        <ScheduleSwitch
          on={hook.enabled}
          describedBy={describedBy}
          disabled={pending}
          onChange={(on) => void change(on)}
        />
      )}
    </li>
  );
}

const MESSAGE_HEAD_CHARACTERS = 40;

/** The first line of what a schedule sends, cut with an ellipsis. */
function messageHead(message: string): string {
  const line = message.trim().split('\n')[0];
  const characters = Array.from(line);
  return characters.length > MESSAGE_HEAD_CHARACTERS
    ? `${characters.slice(0, MESSAGE_HEAD_CHARACTERS).join('')}…`
    : line;
}
