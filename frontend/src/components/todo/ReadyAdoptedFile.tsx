import { useEffect, useId, useRef, useState } from 'react';
import { useI18n } from '@/context/useI18n';
import { downloadFile } from '@/utils/downloadFile';

export function ReadyAdoptedFile({ todoId }: { todoId: string }) {
  const { t } = useI18n();
  const titleId = useId();
  const [filename, setFilename] = useState<string | null>(null);
  const [state, setState] = useState<'saving' | 'saved' | 'failed' | null>(null);
  const mounted = useRef(false);

  useEffect(() => {
    let current = true;
    mounted.current = true;
    void window.electron?.todos
      ?.readAdoptedFileName?.({ id: todoId })
      .then((name) => {
        if (current) setFilename(name);
      })
      .catch((error: unknown) => {
        if (current) console.error('Could not read reviewed file metadata.', error);
      });
    return () => {
      mounted.current = false;
      current = false;
    };
  }, [todoId]);
  if (!filename) return null;

  const save = async () => {
    if (state === 'saving') return;
    setState('saving');
    try {
      const bytes = await window.electron?.todos?.downloadAdoptedFile?.({ id: todoId });
      if (!bytes) throw new Error('The reviewed file is unavailable.');
      if (mounted.current) {
        downloadFile(filename, new Blob([bytes], { type: 'application/octet-stream' }));
        setState('saved');
      }
    } catch {
      if (mounted.current) setState('failed');
    }
  };

  return (
    <section className="action-task__feedback" aria-labelledby={titleId}>
      <h2 id={titleId}>{t('ready.adoptedFile')}</h2>
      <ul>
        <li>
          <span>{filename}</span>
          <button type="button" disabled={state === 'saving'} onClick={() => void save()}>
            {t('history.feedback.saveFile', { name: filename })}
          </button>
        </li>
      </ul>
      {state === 'saved' && <p role="status">{t('ready.downloadStarted')}</p>}
      {state === 'failed' && <p role="alert">{t('history.feedback.saveFailed')}</p>}
    </section>
  );
}
