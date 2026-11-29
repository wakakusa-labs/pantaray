import { Paperclip, Plus } from 'lucide-react';
import { useEffect, useRef, useState } from 'react';
import { flushSync } from 'react-dom';

import { ComposerAttachments } from '@/components/agent-overlay/ComposerAttachments';
import { ATTACHMENT_ACCEPT } from '@/components/agent-overlay/attachmentStaging';
import { isImeKey } from '@/components/ui/imeKey';
import { useI18n } from '@/context/useI18n';
import type { TodoImportAttachments } from '@/todos/useTodoImport';

import { useImportBarFiles } from './useImportBarFiles';

import './todo.css';
import './todoImportBar.css';

/** A drag carrying files, not text or a link meant for a field it passes over. */
const carriesFiles = (event: DragEvent) => event.dataTransfer?.types.includes('Files') === true;

/**
 * The button under the list that opens an area for text of any length and documents and images
 * attached, dropped or pasted, which Pantaray drafts TODOs from. Enter sends; Shift+Enter starts
 * a new line and an IME's Enter is the IME's. The text and files empty once the import started,
 * and the area closes. Closing it otherwise keeps them for the next opening.
 */
export function TodoImportBar({
  disabled,
  dropTarget,
  onImport,
}: {
  /** The list on screen is not the one selected yet, so nothing is imported into it. */
  disabled: boolean;
  /** Where files dropped open the area and attach: the list's column, closed or open. */
  dropTarget: HTMLElement | null;
  /** Resolves true once the import started, which empties and closes the area. */
  onImport: (text: string, attachments: TodoImportAttachments) => Promise<boolean>;
}) {
  const { t } = useI18n();
  const openRef = useRef<HTMLButtonElement>(null);
  const fieldRef = useRef<HTMLTextAreaElement>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);
  // The text and files are this component's, so they outlast the area closing.
  const [open, setOpen] = useState(false);
  const files = useImportBarFiles();
  const [text, setText] = useState('');
  // The text as last typed, which a send reads once its answer comes.
  const textRef = useRef('');
  const changeText = (next: string) => {
    textRef.current = next;
    setText(next);
  };
  const [sending, setSending] = useState(false);
  const filled = text.trim() !== '' || files.attachments.length > 0;
  const canSend = !sending && !files.busy && filled;

  // Rendered at once so the focus lands on what is now shown.
  const show = () => {
    flushSync(() => setOpen(true));
    fieldRef.current?.focus();
  };
  const close = () => {
    flushSync(() => setOpen(false));
    openRef.current?.focus();
  };

  // Files added while a send is answering would miss it and then be cleared with the sent ones.
  const attach = (picked: readonly File[]) => {
    if (disabled || sending || picked.length === 0) return;
    if (!open) show();
    void files.attach(picked);
  };
  // The drop listener reads the latest attach, which closes over this render's state.
  const attachRef = useRef(attach);
  useEffect(() => {
    attachRef.current = attach;
  });
  useEffect(() => {
    if (!dropTarget) return;
    const over = (event: DragEvent) => {
      if (carriesFiles(event)) event.preventDefault();
    };
    const drop = (event: DragEvent) => {
      if (!carriesFiles(event)) return;
      event.preventDefault();
      attachRef.current(Array.from(event.dataTransfer?.files ?? []));
    };
    dropTarget.addEventListener('dragover', over);
    dropTarget.addEventListener('drop', drop);
    return () => {
      dropTarget.removeEventListener('dragover', over);
      dropTarget.removeEventListener('drop', drop);
    };
  }, [dropTarget]);

  const send = async () => {
    if (!canSend) return;
    setSending(true);
    const sent = text;
    // Text typed while the send was answering is the next one, so only the sent text is cleared.
    if (await onImport(sent, files.payload)) {
      if (textRef.current === sent) changeText('');
      files.clearSent();
      // The import's pane takes the focus as it opens, so the focus is left where it is.
      setOpen(false);
    }
    setSending(false);
  };

  return (
    <>
      <button
        ref={openRef}
        type="button"
        className="todo-import-open"
        aria-expanded={open}
        hidden={open}
        disabled={disabled}
        onClick={show}
      >
        {t('todo.add.importOpen')}
        <span className="todo-import-open__plus" aria-hidden="true">
          <Plus size={18} strokeWidth={1.8} />
        </span>
      </button>
      {open ? (
        <fieldset
          className="todo-import-bar"
          disabled={disabled}
          onKeyDown={(event) => {
            if (event.key !== 'Escape' || isImeKey(event)) return;
            event.preventDefault();
            close();
          }}
        >
          <ComposerAttachments
            attachments={files.attachments}
            failure={files.failure}
            readOnly={sending}
            focusAfterLastRemoved={fieldRef}
            onRemove={files.remove}
          />
          <textarea
            ref={fieldRef}
            rows={1}
            className="todo-import-bar__field"
            aria-label={t('todo.add.importLabel')}
            placeholder={t('todo.add.importPlaceholder')}
            value={text}
            onChange={(event) => changeText(event.target.value)}
            onKeyDown={(event) => {
              if (event.key !== 'Enter' || event.shiftKey || isImeKey(event)) return;
              event.preventDefault();
              void send();
            }}
            onPaste={(event) => {
              const pasted = Array.from(event.clipboardData.files);
              if (pasted.length === 0) return;
              event.preventDefault();
              attach(pasted);
            }}
          />
          <div className="todo-import-bar__choices">
            <input
              ref={fileInputRef}
              type="file"
              hidden
              multiple
              accept={ATTACHMENT_ACCEPT}
              onChange={(event) => {
                const picked = Array.from(event.target.files ?? []);
                // Reset so picking the same file again still fires a change event.
                event.target.value = '';
                attach(picked);
              }}
            />
            <button
              type="button"
              className="todo-import-bar__choice todo-import-bar__attach"
              disabled={sending}
              onClick={() => fileInputRef.current?.click()}
            >
              <Paperclip size={15} strokeWidth={1.8} aria-hidden="true" />
              {t('todo.add.attach')}
            </button>
            <button
              type="button"
              className="todo-import-bar__choice todo-import-bar__close"
              onClick={close}
            >
              {t('common.close')}
            </button>
            <button
              type="button"
              className="todo-import-bar__choice todo-import-bar__send"
              disabled={!canSend}
              onClick={() => void send()}
            >
              {t('todo.add.import')}
            </button>
          </div>
        </fieldset>
      ) : null}
    </>
  );
}
