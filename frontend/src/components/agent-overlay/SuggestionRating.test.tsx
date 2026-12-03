import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { UiLanguageProvider } from '@/context/UiLanguageContext';
import type {
  SuggestionRateRequest,
  SuggestionRatingView,
} from '../../../electron/src/suggestions/suggestionRating';
import { SuggestionRating } from './SuggestionRating';

type Rating = SuggestionRateRequest['rating'];

const TODO_ID = 'todo-1';
let stored: SuggestionRatingView;
const readRating = vi.fn(async () => stored);
const rate = vi.fn(async ({ rating }: SuggestionRateRequest) => {
  stored = { ...stored, rating };
  return stored;
});
const deleteTodo = vi.fn(async () => ({ kind: 'ok' as const, result: {} }));

async function renderRating(view: Partial<SuggestionRatingView> = {}) {
  stored = { rating: null, deletableTodoId: TODO_ID, ...view };
  render(
    <UiLanguageProvider initialLanguage="ja">
      <SuggestionRating suggestionId="sug-1" />
    </UiLanguageProvider>
  );
  await act(async () => {});
}

const good = () => screen.getByRole('button', { name: '良い' });
const bad = () => screen.getByRole('button', { name: '良くない' });
const field = () => screen.getByRole('textbox', { name: 'どこが良くなかったか（任意）' });
const send = () => screen.getByRole('button', { name: '送信' });
const press = (button: HTMLElement) => act(async () => fireEvent.click(button));
const rated = (): Rating[] => rate.mock.calls.map(([request]) => request.rating);

beforeEach(() => {
  readRating.mockClear();
  rate.mockClear();
  deleteTodo.mockClear();
  Object.defineProperty(window, 'electron', {
    configurable: true,
    value: { suggestions: { readRating, rate }, todos: { delete: deleteTodo } },
  });
});

afterEach(() => {
  cleanup();
});

describe('SuggestionRating', () => {
  it('shows the stored rating and takes a pressed one back', async () => {
    await renderRating({ rating: { kind: 'good' } });

    expect(readRating).toHaveBeenCalledWith({ suggestionId: 'sug-1' });
    expect(good()).toHaveAttribute('aria-pressed', 'true');
    await press(good());
    await press(bad());
    await press(good());

    expect(rated()).toEqual([null, { kind: 'bad', reason: null }, { kind: 'good' }]);
    expect(good()).toHaveAttribute('aria-pressed', 'true');
    expect(bad()).toHaveAttribute('aria-pressed', 'false');
    expect(screen.queryByRole('textbox')).not.toBeInTheDocument();
  });

  it('bad alone deletes nothing; the arrow waits for words or the box', async () => {
    await renderRating();

    await press(bad());

    expect(field()).toHaveFocus();
    expect(send()).toBeDisabled();
    fireEvent.change(field(), { target: { value: '   ' } });
    expect(send()).toBeDisabled();
    fireEvent.click(screen.getByRole('checkbox', { name: 'TODO を削除する' }));
    expect(send()).toBeEnabled();
    expect(deleteTodo).not.toHaveBeenCalled();
  });

  it('sends the reason on Enter, never on an IME Enter, then shows it instead of the box', async () => {
    await renderRating();
    await press(bad());
    fireEvent.change(field(), { target: { value: 'もう終わっていた' } });

    fireEvent.keyDown(field(), { key: 'Enter', isComposing: true });
    expect(rate).toHaveBeenCalledTimes(1);
    await act(async () => fireEvent.keyDown(field(), { key: 'Enter' }));

    expect(rated()[rated().length - 1]).toEqual({ kind: 'bad', reason: 'もう終わっていた' });
    expect(screen.queryByRole('textbox')).not.toBeInTheDocument();
    expect(screen.getByText('もう終わっていた')).toBeInTheDocument();
    expect(deleteTodo).not.toHaveBeenCalled();
  });

  it('with the box checked, records the reason before deleting the TODO', async () => {
    const order: string[] = [];
    rate.mockImplementation(async ({ rating }) => {
      order.push(`rate:${rating?.kind}`);
      stored = { ...stored, rating };
      return stored;
    });
    deleteTodo.mockImplementation(async () => {
      order.push('delete');
      return { kind: 'ok' as const, result: {} };
    });
    await renderRating();
    await press(bad());
    fireEvent.change(field(), { target: { value: '自分の担当ではない' } });
    fireEvent.click(screen.getByRole('checkbox', { name: 'TODO を削除する' }));

    await press(send());

    expect(order).toEqual(['rate:bad', 'rate:bad', 'delete']);
    expect(deleteTodo).toHaveBeenCalledWith({ todo_id: TODO_ID });
    expect(screen.getByText('自分の担当ではない')).toBeInTheDocument();
  });

  it.each([
    ['refused', async () => ({ kind: 'refused' as const, code: 'TODO_BUSY' as const })],
    [
      'failed',
      async (): Promise<never> => {
        throw new Error('backend unavailable');
      },
    ],
  ])('keeps the saved reason and lets a %s delete be sent again', async (_, firstDelete) => {
    deleteTodo.mockImplementationOnce(firstDelete as never);
    await renderRating();
    await press(bad());
    fireEvent.change(field(), { target: { value: '自分の担当ではない' } });
    fireEvent.click(screen.getByRole('checkbox', { name: 'TODO を削除する' }));

    await press(send());

    expect(screen.getByRole('alert')).toBeInTheDocument();
    expect(screen.getByText('自分の担当ではない')).toBeInTheDocument();
    expect(screen.getByRole('checkbox', { name: 'TODO を削除する' })).toBeChecked();
    await press(send());

    expect(rated()).toEqual([
      { kind: 'bad', reason: null },
      { kind: 'bad', reason: '自分の担当ではない' },
    ]);
    expect(deleteTodo).toHaveBeenCalledTimes(2);
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    expect(screen.queryByRole('textbox')).not.toBeInTheDocument();
    expect(screen.getByText('自分の担当ではない')).toBeInTheDocument();
  });

  it('tells the view when the box opens and closes, by ×, by send, or not after a failed delete', async () => {
    const opened: boolean[] = [];
    stored = { rating: null, deletableTodoId: TODO_ID };
    render(
      <UiLanguageProvider initialLanguage="ja">
        <SuggestionRating suggestionId="sug-1" onBoxOpenChange={(open) => opened.push(open)} />
      </UiLanguageProvider>
    );
    await act(async () => {});
    const close = () => screen.getByRole('button', { name: '閉じる' });

    await press(bad());
    await press(close());
    expect(bad()).toHaveAttribute('aria-pressed', 'true');
    expect(screen.queryByRole('textbox')).not.toBeInTheDocument();
    await press(bad());
    await press(bad());
    deleteTodo.mockImplementationOnce(async () => {
      throw new Error('backend unavailable');
    });
    fireEvent.click(screen.getByRole('checkbox', { name: 'TODO を削除する' }));
    await press(send());
    expect(close()).toBeInTheDocument();
    await press(send());

    expect(opened).toEqual([true, false, true, false]);
    expect(rated()).toEqual([{ kind: 'bad', reason: null }, null, { kind: 'bad', reason: null }]);
  });

  it('stays away without breaking the view around it when the read throws', async () => {
    readRating.mockImplementationOnce(() => {
      throw new TypeError('readRating is not a function');
    });
    render(
      <UiLanguageProvider initialLanguage="ja">
        <p>提案の本文</p>
        <SuggestionRating suggestionId="sug-1" />
      </UiLanguageProvider>
    );
    await act(async () => {});

    expect(screen.getByText('提案の本文')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '良い' })).not.toBeInTheDocument();
  });

  it('has no box to delete with when the suggestion has no TODO left', async () => {
    await renderRating({ deletableTodoId: null });

    await press(bad());

    expect(field()).toBeInTheDocument();
    expect(screen.queryByRole('checkbox')).not.toBeInTheDocument();
  });
});
