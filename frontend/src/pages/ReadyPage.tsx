import { useEffect, useId, useRef, useState } from 'react';
import { FileText, ListPlus, Trash2 } from 'lucide-react';
import { Link } from 'react-router-dom';

import { htmlPreviewDocument } from '@/components/task/previewZoom';
import { useI18n } from '@/context/useI18n';
import { DEFAULT_TODO_SELECTION, todoSelectionSearch } from '@/todos/todoSelection';

import { buildReadyPdfUrl } from '../../electron/src/protocol/actionFileUrl';
import type { ReadyItem } from '../../electron/src/todos/readyFetch';
import './readyPage.css';

const readyOperations = [
  { operation: 'adopt', Icon: ListPlus, label: 'ready.adopt', name: 'ready.adoptNamed' },
  { operation: 'discard', Icon: Trash2, label: 'ready.discard', name: 'ready.discardNamed' },
] as const;
type ReadyOperation = (typeof readyOperations)[number]['operation'];
type ReadyNotice =
  | { kind: 'discarded' | 'unavailable' | 'failed' }
  | { kind: 'adopted'; todoId: string };

type Preview = { kind: 'text' | 'html'; content: string } | { kind: 'unavailable' | 'failed' };

function ReadyPreview({ item }: { item: ReadyItem }) {
  const { t } = useI18n();
  const [preview, setPreview] = useState<Preview | null>(null);
  const { id, filename } = item;

  const isPdf = /\.pdf$/i.test(filename);
  useEffect(() => {
    if (isPdf) return;
    let current = true;
    async function load() {
      try {
        const bytes = await readyBridge().readReadyFile({ id });
        if (!current) return;
        if (bytes === null) {
          setPreview({ kind: 'unavailable' });
        } else {
          const content = new TextDecoder().decode(bytes);
          setPreview({ kind: /\.html?$/i.test(filename) ? 'html' : 'text', content });
        }
      } catch {
        if (current) setPreview({ kind: 'failed' });
      }
    }
    void load();
    return () => {
      current = false;
    };
  }, [filename, id, isPdf]);

  return (
    <div className="ready-page__preview">
      {isPdf ? (
        <iframe title={filename} src={buildReadyPdfUrl(id)} />
      ) : preview === null ? (
        <p role="status">{t('common.loading')}</p>
      ) : preview.kind === 'html' ? (
        <iframe title={filename} sandbox="" srcDoc={htmlPreviewDocument(preview.content)} />
      ) : preview.kind === 'text' ? (
        <pre>{preview.content}</pre>
      ) : (
        <p role="alert">
          {t(preview.kind === 'unavailable' ? 'ready.unavailable' : 'ready.previewFailed')}
        </p>
      )}
    </div>
  );
}

function readyBridge() {
  const bridge = window.electron?.todos;
  if (!bridge) throw new Error('Ready bridge is unavailable.');
  return bridge;
}

export default function ReadyPage() {
  const { t, formatDateTime } = useI18n();
  const headingId = useId();
  const heading = useRef<HTMLHeadingElement>(null);
  const inFlight = useRef<AbortController | null>(null);
  const readRevision = useRef(0);
  const [items, setItems] = useState<ReadyItem[] | null>(null);
  const [loadingError, setLoadingError] = useState(false);
  const [reload, setReload] = useState(0);
  const [openId, setOpenId] = useState<string | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [notice, setNotice] = useState<ReadyNotice | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    const load = async () => {
      const revision = ++readRevision.current;
      const current = () => !controller.signal.aborted && revision === readRevision.current;
      try {
        const items = await readyBridge().listReady();
        if (current()) {
          setItems(items.filter((item) => Date.parse(item.expires_at) > Date.now()));
          setLoadingError(false);
        }
      } catch {
        if (current()) setLoadingError(true);
      }
    };
    void load();
    const refreshOnFocus = () => {
      if (!inFlight.current) void load();
    };
    window.addEventListener('focus', refreshOnFocus);
    return () => {
      controller.abort();
      window.removeEventListener('focus', refreshOnFocus);
    };
  }, [reload]);

  useEffect(() => () => inFlight.current?.abort(), []);

  function focusAfterRemoval(ids: ReadonlySet<string>) {
    const item = document.activeElement
      ?.closest('[data-ready-item]')
      ?.getAttribute('data-ready-item');
    if (item && ids.has(item)) heading.current?.focus({ preventScroll: true });
  }

  useEffect(() => {
    if (!items?.length) return;
    const times = items.map(({ expires_at }) => Date.parse(expires_at));
    const timer = window.setTimeout(
      () => {
        const now = Date.now();
        const expired = new Set(
          items.filter(({ expires_at }) => Date.parse(expires_at) <= now).map(({ id }) => id)
        );
        focusAfterRemoval(expired);
        setItems((current) => current?.filter(({ id }) => !expired.has(id)) ?? null);
      },
      Math.max(0, Math.min(...times) - Date.now())
    );
    return () => window.clearTimeout(timer);
  }, [items]);

  async function perform(item: ReadyItem, operation: ReadyOperation) {
    if (inFlight.current) return;
    const controller = new AbortController();
    inFlight.current = controller;
    setBusyId(item.id);
    setNotice(null);
    try {
      const bridge = readyBridge();
      let next: ReadyNotice;
      if (operation === 'adopt') {
        const todoId = await bridge.adoptReady({ id: item.id });
        next = todoId === null ? { kind: 'unavailable' } : { kind: 'adopted', todoId };
      } else {
        await bridge.discardReady({ id: item.id });
        next = { kind: 'discarded' };
      }
      if (controller.signal.aborted) return;
      readRevision.current += 1;
      focusAfterRemoval(new Set([item.id]));
      setItems((current) => current?.filter(({ id }) => id !== item.id) ?? null);
      setNotice(next);
    } catch {
      if (!controller.signal.aborted) setNotice({ kind: 'failed' });
    } finally {
      inFlight.current = null;
      if (!controller.signal.aborted) setBusyId(null);
    }
  }

  return (
    <section className="ready-page" aria-labelledby={headingId}>
      <header className="ready-page__header">
        <h1 id={headingId} ref={heading} tabIndex={-1}>
          {t('nav.ready')}
        </h1>
      </header>
      <div className="ready-page__panel">
        <div className="ready-page__content">
          {notice && (
            <p className="ready-page__notice" role={notice.kind === 'failed' ? 'alert' : 'status'}>
              {t(`ready.${notice.kind}`)}
              {notice.kind === 'adopted' && (
                <Link
                  to={{
                    pathname: '/history',
                    search: todoSelectionSearch({
                      ...DEFAULT_TODO_SELECTION,
                      todoId: notice.todoId,
                    }),
                  }}
                >
                  {t('ready.openTodo')}
                </Link>
              )}
            </p>
          )}
          {loadingError ? (
            <p className="ready-page__notice" role="alert">
              {t('ready.loadFailed')}
              <button
                type="button"
                onClick={() => {
                  heading.current?.focus({ preventScroll: true });
                  setLoadingError(false);
                  setReload((current) => current + 1);
                }}
              >
                {t('ready.retry')}
              </button>
            </p>
          ) : null}
          {!items ? (
            !loadingError && (
              <p className="ready-page__placeholder" role="status">
                {t('common.loading')}
              </p>
            )
          ) : items.length === 0 ? (
            <p className="ready-page__placeholder">{t('ready.empty')}</p>
          ) : (
            <ul className="ready-page__list">
              {items.map((item) => (
                <li
                  className="ready-page__item"
                  data-ready-item={item.id}
                  key={item.id}
                  aria-busy={busyId === item.id}
                >
                  <FileText className="ready-page__file-icon" size={18} aria-hidden="true" />
                  <div className="ready-page__file">
                    <h2>
                      <button
                        type="button"
                        className="ready-page__title"
                        aria-expanded={openId === item.id}
                        onClick={() =>
                          setOpenId((current) => (current === item.id ? null : item.id))
                        }
                      >
                        {item.title}
                      </button>
                    </h2>
                    <p>{item.filename}</p>
                    <time dateTime={item.expires_at}>
                      {t('ready.expires', { date: formatDateTime(new Date(item.expires_at)) })}
                    </time>
                  </div>
                  <div className="ready-page__actions">
                    {readyOperations.map(({ operation, Icon, label, name }) => (
                      <button
                        key={operation}
                        type="button"
                        data-ready-operation={operation}
                        aria-label={t(name, { title: item.title })}
                        aria-disabled={busyId !== null}
                        onClick={() => void perform(item, operation)}
                      >
                        <Icon size={15} aria-hidden="true" />
                        {t(label)}
                      </button>
                    ))}
                  </div>
                  {openId === item.id && <ReadyPreview key={item.id} item={item} />}
                </li>
              ))}
            </ul>
          )}
        </div>
      </div>
    </section>
  );
}
