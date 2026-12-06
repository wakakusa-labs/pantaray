import { defineMessages } from './defineMessages';

/**
 * A conversation's schedules and the list of them in Settings: whether each runs and what
 * turned it off. When one runs is worded
 * by `scheduleText.ts` with the approval panel's words (`overlay.approvalRequired.hook.*`).
 */
export const SCHEDULE_MESSAGES = defineMessages({
  en: {
    'schedules.notWatching': "Recording is off, so it isn't watching for now.",
    'schedules.notWatchingService':
      "It can't read your connected mail or chat, so it isn't watching for now.",
    'schedules.notWatchingCalendar':
      "It can't read your connected calendar, so it isn't watching for now.",
    'schedules.notWatchingDrive':
      "It can't read your connected Google Drive, so it isn't watching for now.",
    'schedules.resume': 'Turn back on',
    'schedules.switch': 'Run this schedule',
    'schedules.changeFailed': "Couldn't change it. Try again.",
    'schedules.strip.label': "This conversation's schedules",
    'schedules.strip.empty':
      'No schedules in this conversation yet. To set one up, ask Pantaray something like “every Monday, do …”.',
    'schedules.strip.line': '{when}: {destination}.',
    'schedules.strip.withNext': '{sentence} Next: {time}.',
    'schedules.strip.stoppedTurn':
      'This schedule ({when}) failed several times in a row, so it was turned off.',
    'schedules.strip.stoppedStart':
      "This schedule ({when}) couldn't start several times in a row, so it was turned off.",
    'schedules.strip.failedHere': 'You can see how it failed in the conversation above.',
    'schedules.strip.failedThere': 'You can see how it failed in the conversations it started.',
    'schedules.next': 'Next: {time}',
    'schedules.askedIn': 'Asked in “{title}”',
    'schedules.askedInUntitled': 'Asked in a conversation',
    'schedules.forTodo': 'For the TODO “{title}”',
    'schedules.stopped': 'Turned off automatically',
    'schedules.stopped.turnFailed': 'It failed several times in a row, so it was turned off.',
    'schedules.stopped.startFailed':
      "It couldn't start several times in a row, so it was turned off.",
    'schedules.settings.title': 'Schedules',
    'schedules.settings.description':
      'What you asked for in conversations, and follow-ups on your TODOs, to run later.',
    'schedules.settings.loading': 'Loading…',
    'schedules.settings.loadFailed': "Couldn't load the schedules.",
    'schedules.settings.empty': 'No schedules yet.',
    'schedules.detail.next': 'Next',
    'schedules.detail.untilNone': 'Not set',
    'schedules.detail.todoConversation': 'Continues the TODO’s conversation',
    'schedules.openConversation': 'Open the conversation',
  },
  ja: {
    'schedules.notWatching': '記録が止まっているので、いまは見ていません。',
    'schedules.notWatchingService':
      '連携しているメールやチャットを読めないので、いまは見ていません。',
    'schedules.notWatchingCalendar': '連携しているカレンダーを読めないので、いまは見ていません。',
    'schedules.notWatchingDrive': '連携しているGoogleドライブを読めないので、いまは見ていません。',
    'schedules.resume': 'オンに戻す',
    'schedules.switch': 'この予定を動かす',
    'schedules.changeFailed': '変えられませんでした。もう一度お試しください。',
    'schedules.strip.label': 'この会話の予定',
    'schedules.strip.empty':
      'この会話の予定はまだありません。「毎週月曜に〜して」のように Pantaray に頼むと作れます。',
    'schedules.strip.line': '{when}、{destination}。',
    'schedules.strip.withNext': '{sentence}次は {time} です。',
    'schedules.strip.stoppedTurn': '{when}の予定は、続けて失敗したのでオフにしました。',
    'schedules.strip.stoppedStart': '{when}の予定は、続けて始められなかったのでオフにしました。',
    'schedules.strip.failedHere': '失敗したときの様子は、上の会話で見られます。',
    'schedules.strip.failedThere': '失敗したときの様子は、そのとき始めた会話で見られます。',
    'schedules.next': '次は {time}',
    'schedules.askedIn': '「{title}」で頼みました',
    'schedules.askedInUntitled': '会話で頼みました',
    'schedules.forTodo': 'TODO「{title}」の予定です',
    'schedules.stopped': '自動でオフ',
    'schedules.stopped.turnFailed': '続けて失敗したのでオフにしました。',
    'schedules.stopped.startFailed': '続けて始められなかったのでオフにしました。',
    'schedules.settings.title': '予定',
    'schedules.settings.description': '会話で頼んだ予定と、TODO の続きを進める予定です。',
    'schedules.settings.loading': '読み込み中…',
    'schedules.settings.loadFailed': '予定を読み込めませんでした。',
    'schedules.settings.empty': 'まだ予定はありません。',
    'schedules.detail.next': '次',
    'schedules.detail.untilNone': '決めていません',
    'schedules.detail.todoConversation': 'TODO の会話を続けます',
    'schedules.openConversation': '会話を開く',
  },
});
