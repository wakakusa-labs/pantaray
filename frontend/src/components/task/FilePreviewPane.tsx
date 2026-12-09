import { useEffect, useId, useMemo, useState } from 'react';
import { Check, Copy, X } from 'lucide-react';

import type { TaskFileTarget } from '../../../electron/src/actions/actionFileAccess';
import type { ActionCommentaryFileRequest } from '../../../electron/src/ipc/schemas/actionFiles';
import { buildActionFileUrl } from '../../../electron/src/protocol/actionFileUrl';
import { ToolDiffView } from '@/components/action-conversation/ToolDiffView';
import { parseMultiFileDiff } from '@/components/action-conversation/toolDiff';
import { MarkdownBlock } from '@/components/agent-overlay/MarkdownRenderer';
import { useClipboardCopy } from '@/components/agent-overlay/useClipboardCopy';
import { useI18n } from '@/context/useI18n';

import { FileOpenMenu, type FileOpenMenuItem } from './FileOpenMenu';
import { offersQuickLook, type TaskFile } from './taskFiles';
import { htmlPreviewDocument, usePreviewZoom } from './previewZoom';
import './taskFiles.css';

const COPY = {
  en: {
    open: 'Open',
    reveal: 'Show in Finder',
    quickLook: 'Quick Look',
    openInApp: 'Open in default app',
    openWithApp: 'Open with…',
    copyPath: 'Copy path',
    pathCopied: 'Copied',
    copyFailed: "Couldn't copy",
    close: 'Close preview',
    loading: 'Loading…',
    frozenVersion: 'Version from this reply',
    truncated: 'Showing the beginning only.',
    appOnly: 'Open this file from the Open menu.',
    unavailable: "This file can't be shown here.",
    renderFailed: "This page couldn't be shown.",
    openFailed: "Couldn't open the file.",
  },
  ja: {
    open: '開く',
    reveal: 'Finder で表示',
    quickLook: 'Quick Look で見る',
    openInApp: '既定のアプリで開く',
    openWithApp: 'アプリを選んで開く…',
    copyPath: 'パスをコピー',
    pathCopied: 'コピーしました',
    copyFailed: 'コピーできませんでした',
    close: 'プレビューを閉じる',
    loading: '読み込んでいます…',
    frozenVersion: 'この発言時点の版',
    truncated: '途中まで表示しています。',
    appOnly: 'このファイルは「開く」から見られます。',
    unavailable: 'このファイルはここでは表示できません。',
    renderFailed: 'このページを表示できませんでした。',
    openFailed: 'ファイルを開けませんでした。',
  },
} as const;

/** Quick Look draws these; a text file already reads in the preview itself. */

// The path is what the button copies, so it stays readable: the folders in the middle give way
// first, and the name it ends with stays.
const PATH_DISPLAY_MAX_CHARS = 64;

function middleEllipsis(path: string): string {
  if (path.length <= PATH_DISPLAY_MAX_CHARS) return path;
  const tail = Math.ceil(PATH_DISPLAY_MAX_CHARS * 0.6);
  return `${path.slice(0, PATH_DISPLAY_MAX_CHARS - tail - 1)}…${path.slice(-tail)}`;
}

type OpenWay = 'reveal' | 'quickLook' | 'openInApp' | 'openWithApp';

type ZoomablePreviewProps =
  | Readonly<{ kind: 'page'; title: string; html: string }>
  | Readonly<{ kind: 'image'; alt: string; url: string }>;

/** A converted document or an image, fitted to the pane's width; a pinch zooms it. */
function ZoomablePreview(props: ZoomablePreviewProps) {
  const { viewportRef, extentRef, boxRef, onFrameLoad, onImageLoad } = usePreviewZoom();
  return (
    <div ref={viewportRef} className="task-file-zoom">
      <div ref={extentRef} className="task-file-zoom__extent">
        <div ref={boxRef} className="task-file-zoom__box">
          {props.kind === 'page' ? (
            <iframe
              className="task-file-zoom__frame"
              title={props.title}
              // Never with allow-scripts: see previewZoom.
              sandbox="allow-same-origin"
              srcDoc={htmlPreviewDocument(props.html)}
              onLoad={onFrameLoad}
            />
          ) : (
            <img
              className="task-file-zoom__image"
              src={props.url}
              alt={props.alt}
              onLoad={onImageLoad}
            />
          )}
        </div>
      </div>
    </div>
  );
}

/** A new revision changes the URL, so the frame loads the PDF again instead of keeping it. */
function pdfUrl(target: TaskFileTarget, filePath: string, revision: string | null): string {
  const url = new URL(buildActionFileUrl(target, filePath));
  if (revision !== null) url.searchParams.set('revision', revision);
  return url.toString();
}

type Content =
  | Readonly<{ kind: 'loading' }>
  | Readonly<{ kind: 'text'; text: string; truncated: boolean }>
  | Readonly<{ kind: 'page'; html: string }>
  | Readonly<{ kind: 'image'; url: string }>
  /** An HTML file, printed to PDF by main so the charts its script draws show. */
  | Readonly<{ kind: 'pdf'; url: string }>
  | Readonly<{ kind: 'unavailable'; renderFailed: boolean }>;

const READ_KINDS = new Set<TaskFile['kind']>([
  'markdown',
  'html',
  'diff',
  'text',
  'document',
  'image',
]);

/**
 * Reads the file, and again for each new revision; the old content stays until the new one
 * arrives. The workspace keys this pane by path, so another file remounts it.
 */
function useFileContent(
  target: TaskFileTarget,
  file: TaskFile,
  revision: string | null,
  commentary?: ActionCommentaryFileRequest
): Content {
  const actions = window.electron?.actionFiles;
  const read = !commentary && READ_KINDS.has(file.kind) ? actions?.read : undefined;
  const readCommentary = commentary ? actions?.readCommentary : undefined;
  const [content, setContent] = useState<Content>(() =>
    read || readCommentary ? { kind: 'loading' } : { kind: 'unavailable', renderFailed: false }
  );
  const { kind, id } = target;
  useEffect(() => {
    const pending = commentary
      ? readCommentary?.(commentary)
      : read?.({ target: { kind, id }, path: file.path });
    if (!pending) return;
    let active = true;
    let imageUrl: string | null = null;
    pending.then(
      (result) => {
        if (!active) return;
        if (result.kind === 'text') {
          setContent({ kind: 'text', text: result.text, truncated: result.truncated });
        } else if (result.kind === 'html') {
          setContent({ kind: 'page', html: result.html });
        } else if (result.kind === 'image') {
          imageUrl = URL.createObjectURL(new Blob([result.bytes], { type: result.mime }));
          setContent({ kind: 'image', url: imageUrl });
        } else if (result.kind === 'pdf') {
          setContent({ kind: 'pdf', url: result.url });
        } else {
          setContent({ kind: 'unavailable', renderFailed: result.reason === 'render_failed' });
        }
      },
      (error: unknown) => {
        console.error('Failed to read a file for preview', error);
        if (active) setContent({ kind: 'unavailable', renderFailed: false });
      }
    );
    return () => {
      active = false;
      if (imageUrl) URL.revokeObjectURL(imageUrl);
    };
    // revision is not read inside: it only says the file may have changed since.
  }, [read, readCommentary, commentary, kind, id, file.path, revision]);
  return content;
}

type FilePreviewPaneProps = {
  /** The Action or Suggestion whose file this is; main checks the file against it. */
  target: TaskFileTarget;
  file: TaskFile;
  /** The conversation's latest finished run; a new one may have rewritten the file. */
  revision: string | null;
  commentary?: ActionCommentaryFileRequest;
  onClose: () => void;
};

/** One file an Action or a Suggestion produced, shown read-only beside it. */
export function FilePreviewPane({
  target,
  file,
  revision,
  commentary,
  onClose,
}: FilePreviewPaneProps) {
  const { language, t } = useI18n();
  const copy = COPY[language];
  const nameId = useId();
  const content = useFileContent(target, file, commentary ? null : revision, commentary);
  // Text that does not read as a diff stays plain text rather than becoming unreadable.
  const diffs = useMemo(
    () =>
      file.kind === 'diff' && content.kind === 'text' ? parseMultiFileDiff(content.text) : null,
    [file.kind, content]
  );
  const [openFailed, setOpenFailed] = useState(false);
  const { status: copyStatus, copy: copyToClipboard } = useClipboardCopy();

  const run = async (way: OpenWay) => {
    setOpenFailed(false);
    try {
      const result = await window.electron?.actionFiles?.[way]({ target, path: file.path });
      // A cancelled app picker is no failure.
      if (result === undefined || result.kind === 'unavailable') setOpenFailed(true);
    } catch (error) {
      console.error('Failed to open a file', error);
      setOpenFailed(true);
    }
  };
  const item = (label: string, way: OpenWay): FileOpenMenuItem => ({
    label,
    onSelect: () => void run(way),
  });
  const openItems = [
    item(copy.reveal, 'reveal'),
    ...(offersQuickLook(file) ? [item(copy.quickLook, 'quickLook')] : []),
    item(copy.openInApp, 'openInApp'),
    item(copy.openWithApp, 'openWithApp'),
  ];
  const pdfFrame = (url: string) => (
    // Not sandboxed: a sandboxed frame turns plugins off, and the PDF viewer is one. The scheme
    // serves only a PDF of a file its owner names, from an origin of its own.
    <iframe className="task-file-preview__frame" title={file.name} src={url} />
  );

  return (
    <section className="task-file-preview" aria-labelledby={nameId}>
      <header className="task-file-preview__header">
        <div className="task-file-preview__title">
          <h2 id={nameId}>{file.name}</h2>
          {commentary ? (
            <span className="task-file-preview__version">{copy.frozenVersion}</span>
          ) : (
            <button
              type="button"
              className="task-file-preview__path"
              aria-label={`${copy.copyPath}: ${file.path}`}
              data-tooltip={file.path}
              onClick={() => void copyToClipboard(() => file.path)}
            >
              <span className="task-file-preview__path-text">{middleEllipsis(file.path)}</span>
              {copyStatus === 'copied' ? (
                <Check size={12} strokeWidth={1.8} aria-hidden />
              ) : (
                <Copy size={12} strokeWidth={1.8} aria-hidden />
              )}
            </button>
          )}
          <span className="action-conversation__sr-only" aria-live="polite">
            {copyStatus === 'copied'
              ? copy.pathCopied
              : copyStatus === 'failed'
                ? copy.copyFailed
                : ''}
          </span>
        </div>
        {commentary ? null : <FileOpenMenu label={copy.open} items={openItems} />}
        <button
          type="button"
          className="task-file-preview__close"
          aria-label={copy.close}
          data-tooltip={copy.close}
          onClick={onClose}
        >
          <X size={16} strokeWidth={1.8} aria-hidden />
        </button>
      </header>
      {openFailed ? (
        <p className="task-file-preview__alert" role="alert">
          {copy.openFailed}
        </p>
      ) : null}
      <div className="task-file-preview__body">
        {!commentary && file.kind === 'pdf' ? (
          pdfFrame(pdfUrl(target, file.path, revision))
        ) : content.kind === 'loading' ? (
          <p className="task-file-preview__status" role="status">
            {copy.loading}
          </p>
        ) : content.kind === 'unavailable' ? (
          <p className="task-file-preview__status" role={commentary ? 'status' : undefined}>
            {commentary
              ? t('overlay.frozenFileUnavailable')
              : file.kind === 'app_only'
                ? copy.appOnly
                : content.renderFailed
                  ? copy.renderFailed
                  : copy.unavailable}
          </p>
        ) : content.kind === 'pdf' ? (
          pdfFrame(content.url)
        ) : content.kind === 'page' ? (
          <ZoomablePreview kind="page" title={file.name} html={content.html} />
        ) : content.kind === 'image' ? (
          <ZoomablePreview kind="image" alt={file.name} url={content.url} />
        ) : (
          <>
            {content.truncated ? (
              <p className="task-file-preview__status">{copy.truncated}</p>
            ) : null}
            {diffs !== null ? (
              <div className="task-file-preview__diffs">
                {diffs.map((diff, index) => (
                  <ToolDiffView key={index} diff={diff} label={diff.path} />
                ))}
              </div>
            ) : file.kind === 'markdown' ? (
              <div className="task-file-preview__document">
                <MarkdownBlock text={content.text} isStreamFinished />
              </div>
            ) : (
              <pre className="task-file-preview__text">{content.text}</pre>
            )}
          </>
        )}
      </div>
    </section>
  );
}
