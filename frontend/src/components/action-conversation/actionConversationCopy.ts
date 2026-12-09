import type {
  ActionConversationRunItem,
  ActionConversationToolItem,
} from '../../../electron/src/actions/actionConversationModel';

import type { ImageGridCopy } from './AttachedImages';

/**
 * 実行が続いている間だけ状態を持つ。終了状態（完了 / 失敗 / キャンセル）は返答そのものが結果なので
 * 状態語を持たない。
 */
type ActiveRunStatus = Extract<ActionConversationRunItem['status'], 'running' | 'approval_pending'>;

export type ActionConversationCopy = {
  conversation: string;
  agentWork: string;
  section: string;
  step: string;
  run: string;
  assistant: string;
  toolImages: ImageGridCopy;
  finalAnswer: string;
  failure: string;
  canceled: string;
  // 画面には出さず、読み上げにだけ渡す実行状態。
  runStatus: Record<ActiveRunStatus, string>;
  // 終わったツールは状態語を持たない。実行中と失敗だけがラベルを持つ。
  toolStatus: Record<LabeledToolStatus, string>;
  // 呼ばれたのに起きなかったツール。失敗ではないので、赤くはせず印だけ残す。
  toolNotRun: string;
  toolResultUnavailable: string;
  // 承認を待って止まっているツール。動いてはいないので「実行中」とは出さない。
  toolAwaitingApproval: string;
};

type ToolStatus = ActionConversationToolItem['entry']['status'];
/** 成功した終了状態は状態語を持たない。返答そのものが結果なので「完了」は出さない。 */
type LabeledToolStatus = Exclude<ToolStatus, 'success'>;

export const COPY: Record<'en' | 'ja', ActionConversationCopy> = {
  en: {
    conversation: 'Action conversation',
    agentWork: "Pantaray's work",
    section: 'Section',
    step: 'Step',
    run: 'Run',
    assistant: 'Assistant',
    toolImages: {
      list: (count) => `${count} screenshot${count === 1 ? '' : 's'}`,
      imageAlt: (position, count) => `Screenshot ${position} of ${count}`,
      open: (position, count) => `Open screenshot ${position} of ${count}`,
      missing: 'Image unavailable',
      lightbox: {
        dialogLabel: 'Screenshot',
        close: 'Close',
        reveal: 'Show in Finder',
      },
    },
    finalAnswer: 'Final answer',
    failure: 'Action failed',
    canceled: 'Action canceled',
    runStatus: {
      running: 'Running',
      approval_pending: 'Waiting for approval',
    },
    toolStatus: {
      processing: 'Running',
      error: 'Failed',
      timeout: 'Timed out',
    },
    toolNotRun: 'Not run',
    toolResultUnavailable: 'Result unavailable',
    toolAwaitingApproval: 'Waiting for approval',
  },
  ja: {
    conversation: 'アクションの会話',
    agentWork: 'Pantarayの作業',
    section: '区間',
    step: 'ステップ',
    run: '実行',
    assistant: 'アシスタント',
    toolImages: {
      list: (count) => `スクリーンショット ${count} 件`,
      imageAlt: (position, count) => `スクリーンショット ${position} / ${count}`,
      open: (position, count) => `スクリーンショット ${position} / ${count} を開く`,
      missing: '画像を表示できません',
      lightbox: {
        dialogLabel: 'スクリーンショット',
        close: '閉じる',
        reveal: 'Finder で表示',
      },
    },
    finalAnswer: '最終回答',
    failure: 'アクションに失敗しました',
    canceled: 'アクションをキャンセルしました',
    runStatus: {
      running: '実行中',
      approval_pending: '確認待ち',
    },
    toolStatus: {
      processing: '実行中',
      error: '失敗',
      timeout: 'タイムアウト',
    },
    toolNotRun: '未実行',
    toolResultUnavailable: '結果未取得',
    toolAwaitingApproval: '承認待ち',
  },
};
